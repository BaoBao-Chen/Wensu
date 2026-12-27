import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Check,
  ChevronDown,
  Columns2,
  Copy,
  Download,
  FileDown,
  FileJson,
  FileText,
  History,
  Link2,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from 'lucide-react'
import { useDocuments, useFeasibilityMatrix, exportRecord } from '@/api/queries'
import {
  useCompareDetailApi,
  useCompareListApi,
  useCompareByIdApi,
} from '@/api/compareApi'
import { request } from '@/api/http'
import type {
  AlignmentScore,
  CompareDetailResult,
  CompareDocDetail,
  CompareEvidence,
  CompareSummary,
  ComparisonMatrixRow,
  DifferenceCard,
  ExportPayload,
  FeasibilityComponents,
  FeasibilityResult,
} from '@/api/types'
import { useUiStore } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import { copyText } from '@/lib/download'
import {
  describeFeasibilityError,
  degradedNoteText,
  FEASIBILITY_SIGNAL_LABELS,
  formatSignalValue,
} from '@/lib/feasibility'
import {
  buildMatrixIndex,
  deriveCandidate,
  getPair,
  resolveMachine,
  type DerivedCandidate,
} from '@/lib/feasibilityMatrix'
import { canAddDoc, isDocReady, MAX_COMPARE_DOCS, statusBlockReason } from '@/lib/compareSelection'
import { docIdTail, duplicateSelectedNames } from '@/lib/histCmpPlanFixes'
import { ClampText } from '@/components/ClampText'
import {
  shortDocName,
  alignInterpretation,
  splitRichText,
  splitConclusion,
  type RichSegment,
} from '@/lib/compareDisplay'
import '@/styles/compare-feasibility.css'
import '@/styles/compare-ext.css'

/** 把含 《文档》/ [来源 N] 的文本渲染为分层片段：文档短名+悬浮全名，来源做上标角标。 */
function RichText({ text }: { text: string }) {
  const segs = splitRichText(text)
  return (
    <>
      {segs.map((s: RichSegment, i) => {
        if (s.type === 'doc') {
          return (
            <span key={i} className="doc-ref" title={s.full}>
              {s.short}
            </span>
          )
        }
        if (s.type === 'src') {
          return (
            <sup key={i} className="src-ref">
              {s.value}
            </sup>
          )
        }
        return <span key={i}>{s.value}</span>
      })}
    </>
  )
}

/** 对齐表单元格：长文 clamp+展开，引用角标独立成行，未提及弱化。 */
function MatrixCell({
  cell,
  onCite,
}: {
  cell: { doc_id: string; found: boolean; text: string; citations: { doc_id: string; chunk_id?: string; ref?: number; index?: number }[] }
  onCite: (docId: string, chunkId: string) => void
}) {
  if (!cell.found) {
    return (
      <td className="cell-empty">
        <span className="cell-none">未提及</span>
      </td>
    )
  }
  return (
    <td>
      <ClampText lines={4} className="cell-clamp">
        <div className="cell-text">{cell.text}</div>
      </ClampText>
      {cell.citations.length > 0 && (
        <div className="cell-cites">
          {cell.citations.map((c, i) => (
            <button
              key={`${c.chunk_id ?? c.ref ?? c.index}-${i}`}
              className="cite"
              onClick={() => onCite(c.doc_id, c.chunk_id ?? '')}
              title="定位下方原文证据"
            >
              {c.ref ?? c.index ?? i + 1}
            </button>
          ))}
        </div>
      )}
    </td>
  )
}

/** 一次最多勾选的文档数（与后端 compare_max_docs、uiStore 对齐） */
const MAX_DOCS = MAX_COMPARE_DOCS

/** P-07 固定六选项；顺序即展示顺序，默认全选 */
const DIMENSION_OPTIONS = [
  '研究问题',
  '核心方法',
  '数据集',
  '评价指标',
  '主要结论',
  '局限',
] as const

const CARD_CATEGORY_META: Record<
  DifferenceCard['category'],
  { label: string; cls: string }
> = {
  method: { label: '方法差异', cls: 'pill orange' },
  metric: { label: '指标口径', cls: 'pill gray' },
  reusable: { label: '可复用', cls: 'pill jade' },
}

const ALIGNMENT_ROWS: { key: keyof AlignmentScore['components']; label: string }[] = [
  { key: 'method', label: '方法重合' },
  { key: 'terminology', label: '术语一致' },
  { key: 'metric', label: '指标可比' },
  { key: 'conclusion', label: '结论互证' },
]

const PLACEHOLDERS = [
  { icon: <Columns2 size={18} />, title: '维度对齐表', desc: '研究问题 / 方法 / 数据集 / 指标 / 结论 / 局限，差异单元格橙色标出' },
  { icon: <Sparkles size={18} />, title: '差异卡片', desc: '按方法差异 / 指标口径 / 可复用三类聚合，附双方原文出处' },
  { icon: <Download size={18} />, title: '对比结论与对齐度', desc: '互补关系小结、维度对齐度，可插入论文第二章' },
]

const EXPORT_FORMATS = [
  { id: 'md' as const, title: 'Markdown', desc: '带引用锚点的 .md', icon: <FileText size={15} /> },
  { id: 'json' as const, title: 'JSON', desc: '结构化数据包 .json', icon: <FileJson size={15} /> },
  { id: 'pdf' as const, title: 'PDF', desc: '内嵌中文字体的报告 .pdf', icon: <FileDown size={15} /> },
]

/** 原文地址：契约 §2.5，#page=N 由浏览器 PDF 阅读器定位（复用问答溯源链路） */
function fileUrl(ev: CompareEvidence): string | null {
  if (!ev.doc_id) return null
  const page = ev.page_start ?? ev.page_end
  return `${import.meta.env.VITE_API_BASE ?? '/api'}/documents/${encodeURIComponent(ev.doc_id)}/file${page != null ? `#page=${page}` : ''}`
}

function pageLabel(ev: CompareEvidence): string {
  if (ev.page_start == null && ev.page_end == null) return '页码不详'
  if (ev.page_end != null && ev.page_end !== ev.page_start) return `第 ${ev.page_start}–${ev.page_end} 页`
  return `第 ${ev.page_start} 页`
}

interface PrecheckState {
  status: 'idle' | 'pending' | 'refused'
  reason: string
  score: number | null
  threshold: number | null
  components: FeasibilityComponents | null
  degraded: boolean
}

const IDLE_PRECHECK: PrecheckState = {
  status: 'idle',
  reason: '',
  score: null,
  threshold: null,
  components: null,
  degraded: false,
}

interface ActiveCite {
  docId: string
  chunkId: string
}

/** 对齐度概览：总体百分比 + 语义解释 + 四维度条，先给结论再给细节。 */
function AlignmentOverview({ alignment }: { alignment: AlignmentScore | null }) {
  const overall = alignment?.overall ?? null
  const interp = alignInterpretation(overall)
  const pct = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v * 100)}%`)
  return (
    <div className={`align-overview tone-${interp.tone}`}>
      <div className="align-overview-top">
        <div className="align-big">
          <span className="align-big-num">{pct(overall)}</span>
          <span className="align-big-lbl">总体对齐度</span>
        </div>
        <div className="align-interp">
          <b>{interp.label}</b>
          <span>{interp.desc}</span>
        </div>
      </div>
      <div className="bars">
        {ALIGNMENT_ROWS.map((row) => {
          const value = alignment?.components?.[row.key] ?? null
          return (
            <div className="bar-row" key={row.key}>
              <span>{row.label}</span>
              <span className="track">
                {value != null && <i style={{ width: `${Math.round(value * 100)}%` }} />}
              </span>
              <span className="v">{pct(value)}</span>
            </div>
          )
        })}
      </div>
      <div className="cmp-hint">对齐度由片段级语义相似度计算，仅供参考；低对齐不代表文档质量差，多为研究视角互补。</div>
    </div>
  )
}

/** 生成中进度：阶段说明 + 已用时计时 + 骨架，缓解 30~90s 等待焦虑。 */
function CompareProgress({ stage }: { stage: 'precheck' | 'generate' }) {
  const [secs, setSecs] = useState(0)
  useEffect(() => {
    const t = window.setInterval(() => setSecs((s) => s + 1), 1000)
    return () => window.clearInterval(t)
  }, [])
  return (
    <div className="cmp-progress" role="status" aria-live="polite">
      <div className="cmp-progress-head">
        <Loader2 size={16} className="spin" />
        <b>{stage === 'precheck' ? '正在进行可比性预检' : '正在检索证据并生成对比'}</b>
        <span className="cmp-progress-time">已用时 {secs}s</span>
      </div>
      <p className="cmp-run-hint">
        {stage === 'precheck'
          ? '先判断两篇是否适合直接对比，通常几秒内完成。'
          : '预检已通过：检索原文片段 → 调用大模型对齐方法/数据/结论 → 计算差异与对齐度，首次约 30～90 秒，请稍候。'}
      </p>
      <div className="cmp-skeleton">
        <div className="cmp-skel-card" />
        <div className="cmp-skel-card" />
        <div className="cmp-skel-card" />
      </div>
    </div>
  )
}

/** 04 跨文档对比：选 2–4 篇 → 逐对可比性预检 → 生成对齐表 / 差异卡 / 对齐度；历史可回读还原 */
export function ComparePage() {
  const navigate = useNavigate()
  const store = useUiStore()
  const { data: docsEnv } = useDocuments({ pageSize: 100 })
  const docs = useMemo(() => docsEnv?.items ?? [], [docsEnv])
  const allDocIds = useMemo(() => docs.map((d) => d.doc_id), [docs])

  // M-062：同名文档计数，用于在卡片上附尾号区分
  const nameCounts = useMemo(() => {
    const m = new Map<string, number>()
    for (const d of docs) m.set(d.doc_name, (m.get(d.doc_name) ?? 0) + 1)
    return m
  }, [docs])

  const detailMutation = useCompareDetailApi()
  const historyQuery = useCompareListApi(20)

  const [selected, setSelected] = useState<string[]>([])
  const [dims, setDims] = useState<string[]>([...DIMENSION_OPTIONS])
  const [question, setQuestion] = useState('')
  const [detail, setDetail] = useState<CompareDetailResult | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const [exporting, setExporting] = useState<string | null>(null)
  const [exportError, setExportError] = useState<string | null>(null)
  const [capHint, setCapHint] = useState<string | null>(null)
  const [precheck, setPrecheck] = useState<PrecheckState>(IDLE_PRECHECK)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [precheckError, setPrecheckError] = useState<{ title: string; message: string } | null>(null)
  const [activeCite, setActiveCite] = useState<ActiveCite | null>(null)
  const [restoringId, setRestoringId] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  // M-062：已选集合中的重复标题（疑似同一文件重复入库）
  const dupSelectedNames = useMemo(
    () => duplicateSelectedNames(selected, docs),
    [selected, docs],
  )

  // 整矩阵快照：进页面拉一次；切换首篇只在本地索引派生，不发逐篇请求
  const matrixQuery = useFeasibilityMatrix()
  const matrix = matrixQuery.data ?? null
  const index = useMemo(() => buildMatrixIndex(matrix?.items), [matrix])

  // L-12：挂载 / 文档清单加载后，把 store 里跨页勾选的文档同步进本地选择态
  // M-048：过滤悬空 / 不存在的 id，并按 MAX_DOCS 截断；净化后回写 store，保持集合干净
  useEffect(() => {
    const known = new Set(allDocIds)
    const synced = store.compareDocIds.filter((id) => known.has(id)).slice(0, MAX_DOCS)
    setSelected((prev) => (JSON.stringify(prev) !== JSON.stringify(synced) ? synced : prev))
    if (JSON.stringify(store.compareDocIds) !== JSON.stringify(synced)) {
      store.setCompareDocIds(synced)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store.compareDocIds, allDocIds.join(',')])

  const syncStore = useCallback((ids: string[]) => store.setCompareDocIds(ids), [store])

  const machine = resolveMachine(selected, matrix, allDocIds)
  const pickIds = selected

  /** 本地派生某篇与首篇的结论（仅选一篇时）；首篇自身不参与配对判定，避免被误标为不可比 */
  const candFor = (id: string): DerivedCandidate | undefined => {
    if (selected.length !== 1 || id === selected[0]) return undefined
    return deriveCandidate(index, selected[0], id)
  }

  const toggle = (id: string) => {
    if (selected.includes(id)) {
      const next = selected.filter((x) => x !== id)
      setSelected(next)
      syncStore(next)
      return
    }
    // P-02：达上限拦截，给 capHint 提示不追加
    if (selected.length >= MAX_DOCS) {
      setCapHint(`最多选择 ${MAX_DOCS} 篇文档，已达上限`)
      return
    }
    if (machine === 'EVALUATING') {
      setCapHint('可比性正在计算中，请稍候几秒再添加下一篇')
      toast('可比性正在计算中，请稍候再试', 'warn')
      return
    }
    // M-049：不论当前选了 0 篇还是 1 篇，非就绪 / 不可比文档一律拦截并给原因
    const doc = docs.find((d) => d.doc_id === id)
    const check = canAddDoc({ targetId: id, targetStatus: doc?.status, selected, matrix })
    if (!check.ok) {
      setCapHint(check.reason)
      return
    }
    const next = [...selected, id]
    setSelected(next)
    syncStore(next)
    setCapHint(null)
  }

  const toggleDim = (dim: string) => {
    setDims((prev) => (prev.includes(dim) ? prev.filter((d) => d !== dim) : [...prev, dim]))
  }

  const runDetail = async (force = false, bypassFeasibility = force) => {
    if (pickIds.length < 2) return
    setDetailError(null)
    try {
      const res = await detailMutation.mutateAsync({
        docIds: pickIds,
        question: question.trim() || undefined,
        dimensions: dims,
        // Q-14：默认复用「同文档 + 同维度 + 同题面」的上次结果，保证同一输入稳定可复现；
        // 只有用户明确点「重算一次」或「强制查看」才 force 重跑（结果会变）
        force,
        bypassFeasibility,
      })
      setDetail(res)
    } catch (err) {
      const msg = err instanceof Error ? err.message : '对比详情请求失败，请重试。'
      setDetailError(msg)
      toast(`对比生成失败：${msg}`, 'error')
    }
  }

  /** P-02：以首篇为基准逐对预检；任一对不可比则拦截，不发起详情请求 */
  const precheckPairs = async (
    ids: string[],
  ): Promise<{ ok: boolean; verdict?: FeasibilityResult }> => {
    const base = ids[0]
    for (const other of ids.slice(1)) {
      const res = await request<FeasibilityResult>('/compare/feasibility', {
        method: 'POST',
        body: { left_doc_id: base, right_doc_id: other },
        timeoutMs: 20_000,
      })
      if (!res.feasible) return { ok: false, verdict: res }
    }
    return { ok: true }
  }

  const runCompare = async (force = false) => {
    if (pickIds.length < 2) return
    setDetail(null)
    setDetailError(null)
    setPrecheckError(null)
    setExportError(null)
    if (force) {
      // 强制查看：跳过后端可行性闸门，直接给参考对比
      await runDetail(true, true)
      return
    }
    setPrecheck({ ...IDLE_PRECHECK, status: 'pending' })
    try {
      const verdict = await precheckPairs(pickIds)
      if (!verdict.ok) {
        const v = verdict.verdict!
        setPrecheck({
          status: 'refused',
          reason: v.reason,
          score: v.score,
          threshold: v.threshold,
          components: v.components,
          degraded: v.degraded,
        })
        toast('未通过可比性预检，可查看下方原因或点击「强制查看对比详情」', 'warn')
        return
      }
      setPrecheck(IDLE_PRECHECK)
      await runDetail()
    } catch (err) {
      setPrecheck(IDLE_PRECHECK)
      const desc = describeFeasibilityError(err)
      setPrecheckError(desc)
      toast(`${desc.title}：${desc.message}`, 'error')
    }
  }

  // 点击对比或产生新结果/错误时，自动把反馈区域滚动进视野，避免“按钮下方屏幕外变了但用户看不见”
  const resultRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const active =
      precheck.status === 'pending' ||
      precheck.status === 'refused' ||
      detailMutation.isPending ||
      detail != null ||
      detailError != null ||
      precheckError != null
    if (active) {
      resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    precheck.status,
    detailMutation.isPending,
    detail,
    detailError,
    precheckError,
  ])

  // ---- 历史回读（P-08）----
  const restored = useCompareByIdApi(restoringId)
  useEffect(() => {
    if (!restoringId || !restored.isSuccess || !restored.data) return
    const d = restored.data as CompareDetailResult & {
      doc_ids?: string[]
      docs?: CompareDocDetail[]
    }
    const restoredDocs = d.docs ?? []
    const ids = d.doc_ids ?? restoredDocs.map((doc) => doc.doc_id)
    setDetail({
      question: d.question ?? '',
      collection: d.collection ?? '',
      docs: restoredDocs,
      conclusion: d.conclusion ?? '',
      differences: d.differences ?? [],
      matrix: d.matrix ?? [],
      difference_cards: d.difference_cards ?? [],
      alignment: d.alignment ?? null,
      dimensions: d.dimensions ?? [],
      comparison_id: d.comparison_id ?? restoringId,
    })
    setSelected(ids)
    syncStore(ids)
    setRestoringId(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [restoringId, restored.isSuccess])

  const openHistory = (id: string) => {
    setRestoringId(id)
    setDetailError(null)
    setPrecheckError(null)
  }

  // ---- 导出（P-01：try/catch，成功才关菜单，失败在结果区顶部显示错误 + 重试）----
  const buildPayload = (format: 'md' | 'json' | 'pdf'): ExportPayload => {
    const citations = (detail?.docs ?? []).flatMap((d) =>
      d.evidences.map((ev) => ({
        doc_id: ev.doc_id,
        doc_name: ev.doc_name,
        section_title: ev.section_title,
        section_path: ev.section_path,
        page_start: ev.page_start,
        page_end: ev.page_end,
        text_snippet: ev.text_snippet,
        score: ev.score,
      })),
    )
    return {
      kind: 'compare',
      format,
      title: '跨文档对比报告',
      question: detail?.question || question,
      answer: detail?.conclusion || '',
      citations,
      comparison: detail
        ? ({
            conclusion: detail.conclusion,
            differences: detail.differences,
            docs: detail.docs,
            matrix: detail.matrix ?? [],
            alignment: detail.alignment,
            dimensions: detail.dimensions ?? dims,
          } as ExportPayload['comparison'])
        : null,
    }
  }

  const onExport = async (format: 'md' | 'json' | 'pdf') => {
    if (!detail || exporting) return
    setExporting(format)
    setExportError(null)
    try {
      await exportRecord(buildPayload(format))
      setExportOpen(false)
    } catch (err) {
      setExportError(err instanceof Error ? err.message : '导出失败，请重试')
    } finally {
      setExporting(null)
    }
  }

  const onCopyConclusion = async () => {
    if (!detail?.conclusion) return
    const ok = await copyText(detail.conclusion)
    if (ok) {
      setCopied(true)
      toast('已复制结论')
      window.setTimeout(() => setCopied(false), 1600)
    } else {
      toast('复制失败', 'warn')
    }
  }

  /** P-06「插入到第二章」：把本轮对比整理成可直接粘进论文第二章的 Markdown 草稿（含对齐度与出处） */
  const onInsertChapter = async () => {
    if (!detail) return
    const names = detail.docs.map((d) => d.doc_name)
    const pct = (v?: number | null) => (typeof v === 'number' ? `${Math.round(v * 100)}%` : '—')
    const lines = [
      '## 2.x 文献对比分析',
      '',
      `> 对比对象：${names.join('、')}`,
      `> 生成时间：${new Date().toLocaleString('zh-CN')}`,
      '',
      '### 对比结论',
      '',
      detail.conclusion || '（本轮未生成结论）',
      '',
      '### 维度对齐度',
      '',
      `- 总体对齐度：${pct(detail.alignment?.overall ?? null)}`,
      `- 方法重合：${pct(detail.alignment?.components?.method ?? null)}　术语一致：${pct(detail.alignment?.components?.terminology ?? null)}　指标可比：${pct(detail.alignment?.components?.metric ?? null)}　结论互证：${pct(detail.alignment?.components?.conclusion ?? null)}`,
      '',
      '### 主要差异',
      '',
      ...(detail.difference_cards?.length
        ? detail.difference_cards.map((c) => `- **${c.category}｜${c.title}**：${c.detail}`)
        : (detail.differences ?? []).map((d) => `- ${d}`)),
    ]
    const ok = await copyText(lines.join('\n'))
    if (ok) {
      toast('已复制第二章草稿（含对齐度与差异）')
    } else {
      toast('复制失败，可先复制结论', 'warn')
    }
  }

  const pairVerdict =
    selected.length === 2 ? getPair(index, selected[0], selected[1]) : undefined

  const signalRows = useMemo(() => {
    const components: FeasibilityComponents | null =
      precheck.components ?? (pairVerdict as unknown as FeasibilityComponents) ?? null
    if (!components) return []
    return [
      { key: 'topic_cosine', label: FEASIBILITY_SIGNAL_LABELS.topic_cosine, value: components.topic_cosine },
      { key: 'discipline_match', label: FEASIBILITY_SIGNAL_LABELS.discipline_match, value: components.discipline_match },
      { key: 'term_overlap', label: FEASIBILITY_SIGNAL_LABELS.term_overlap, value: components.term_overlap },
    ]
  }, [precheck.components, pairVerdict])

  const degradedNote = precheckError ? null : degradedNoteText(precheck.degraded || pairVerdict?.degraded || false)

  const hasResult = !!detail && detail.docs.length > 0
  const busy = precheck.status === 'pending' || detailMutation.isPending
  const alignment = detail?.alignment ?? null
  const diffCards = detail?.difference_cards ?? []

  const alignPct = (v: number | null | undefined): string =>
    v == null ? '—' : `${Math.round(v * 100)}%`

  return (
    <section className="view cmp-view">
      <div className="page-head">
        <div>
          <span className="eyebrow">CROSS DOCUMENT · 差异对照</span>
          <h1 className="page-title">跨文档对比</h1>
          <p className="page-sub">选择 2–4 篇文档，按统一题面对齐方法、数据与结论；差异处会标注双方原文出处。</p>
        </div>
        <div className="head-actions">
          <button className="btn" onClick={() => void runCompare()} disabled={pickIds.length < 2 || busy}>
            <RefreshCw size={16} />
            换一组维度
          </button>
          <div className="export-drop">
            <button
              className="btn primary"
              onClick={() => setExportOpen((v) => !v)}
              disabled={!hasResult}
            >
              {exporting ? <Loader2 size={16} className="spin" /> : <Download size={16} />}
              导出对比报告
              <ChevronDown size={14} className={exportOpen ? 'chev on' : 'chev'} />
            </button>
            {exportOpen && (
              <div className="export-menu">
                {EXPORT_FORMATS.map((f) => (
                  <button key={f.id} onClick={() => void onExport(f.id)} disabled={exporting !== null}>
                    <span className="fi">{f.icon}</span>
                    <span className="f-txt">
                      <b>{f.title}</b>
                      <span>{f.desc}</span>
                    </span>
                    {exporting === f.id && <Loader2 size={14} className="spin" />}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* P-09 / P-02 选择区 */}
      <div className="cmp-picker">
        {docs.length === 0 && <span className="cmp-empty">暂无可选文档</span>}
        {docs.map((p) => {
          const on = pickIds.includes(p.doc_id)
          const cand = candFor(p.doc_id)
          const statusNotReady = !isDocReady(p.status)
          const blocked = !on && machine === 'READY' && cand?.state === 'blocked'
          const unknown = !on && machine === 'READY' && cand?.state === 'unknown'
          const disabled = !on && (blocked || unknown || statusNotReady || machine === 'EVALUATING')
          const reason = statusNotReady ? statusBlockReason(p.status) : cand?.reason
          const dup = (nameCounts.get(p.doc_name) ?? 0) > 1
          const cls = [
            'pick',
            on ? 'on' : '',
            statusNotReady
              ? 'pick--blocked'
              : machine === 'READY' && !on && cand != null
                ? cand.state === 'feasible'
                  ? 'pick--feasible'
                  : cand.state === 'blocked'
                    ? 'pick--blocked'
                    : 'pick--unknown'
                : '',
          ]
            .filter(Boolean)
            .join(' ')
          const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
            if (e.key !== 'Enter' && e.key !== ' ') return
            e.preventDefault()
            if (e.repeat) return
            toggle(p.doc_id)
          }
          return (
            <div
              key={p.doc_id}
              className={cls}
              role="checkbox"
              tabIndex={disabled ? -1 : 0}
              aria-checked={on}
              aria-disabled={disabled || undefined}
              data-reason={disabled ? reason : undefined}
              title={disabled ? reason : p.doc_name}
              onClick={() => toggle(p.doc_id)}
              onKeyDown={onKeyDown}
            >
              <span className="cb">
                <Check size={10} />
              </span>
              <span className="pick-name">{p.doc_name}</span>
              {dup && (
                <span
                  className="pick-id"
                  title={`doc_id: ${p.doc_id}`}
                  style={{ color: 'var(--ink-4)', fontSize: 10, fontWeight: 400 }}
                >
                  #{docIdTail(p.doc_id)}
                </span>
              )}
              <span className="pg">{p.pages != null ? `${p.pages}p` : '—'}</span>
            </div>
          )
        })}
        <div className="pick add" onClick={() => navigate('/library', { state: { intent: 'upload' } })}>
          <Plus size={15} />
          添加文档
        </div>
        <span className="cmp-picker-meta">
          已选 {pickIds.length}/{MAX_DOCS} 篇 · 对比维度 {dims.length} 项
        </span>
      </div>

      {capHint && (
        <div className="cmp-eval-hint" role="status">
          <ShieldAlert size={13} />
          {capHint}
        </div>
      )}

      {dupSelectedNames.length > 0 && (
        <div className="cmp-eval-hint" role="status" style={{ color: 'var(--orange)' }}>
          <ShieldAlert size={13} />
          已选文档中存在同名文档（{dupSelectedNames.join('、')}），请确认不是同一文件重复入库。
        </div>
      )}

      {/* P-07 维度选择 chips */}
      <div className="cmp-dim-row">
        {DIMENSION_OPTIONS.map((dim) => (
          <button
            key={dim}
            className={`dim-chip${dims.includes(dim) ? ' on' : ''}`}
            onClick={() => toggleDim(dim)}
            aria-pressed={dims.includes(dim)}
          >
            {dim}
          </button>
        ))}
      </div>

      <div className="cmp-question-row">
        <input
          className="cmp-question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="对比题面（可选）：这些文档在研究内容、方法、主要结果与局限性上有何差异？"
        />
        <button
          className="btn primary cmp-run"
          onClick={() => void runCompare()}
          disabled={pickIds.length < 2 || busy}
        >
          {detailMutation.isPending ? <Loader2 size={16} className="spin" /> : <Columns2 size={16} />}
          {busy
            ? precheck.status === 'pending'
              ? '正在预检…'
              : '正在生成对比…'
            : pickIds.length === 0
              ? '请先选择第一篇文档'
              : pickIds.length === 1
                ? '请再选一篇文档'
                : '开始对比'}
        </button>
      </div>

      {exportError && (
        <div className="inline-error" role="alert">
          <span>导出失败：{exportError}</span>
          <button onClick={() => void onExport((exporting as 'md' | 'json' | 'pdf') ?? 'md')}>重试</button>
        </div>
      )}

      <div ref={resultRef} className="cmp-result-anchor" style={{ scrollMarginTop: 72 }}>
      <div className="cmp-status-bar">
        <span className="stage-badge">
          {hasResult
            ? `命中片段 ${detail!.docs.reduce((n, d) => n + d.evidence_count, 0)} 段`
            : precheck.status === 'refused'
              ? '未通过可比性预检'
              : busy
                ? '正在预检 / 生成对比…'
                : '对比结果待后端返回'}
        </span>
        {hasResult && (
          <span className="cmp-alignment-head">
            对比维度 {(detail?.dimensions?.length ?? dims.length)} 项
          </span>
        )}
        {alignment?.overall != null && (
          <span className="cmp-alignment-head">总体对齐度 {alignPct(alignment.overall)}</span>
        )}
        {hasResult && detail?.reused && (
          <span className="cmp-alignment-head" title="同一对文档 + 同一维度 + 同一题面，直接复用上一次结果，保证可复现">
            复用上次结果（{detail.created_at ? new Date(detail.created_at).toLocaleString('zh-CN') : '历史记录'}）
          </span>
        )}
        {hasResult && (
          <button
            type="button"
            className="btn sm ghost"
            onClick={() => {
              toast('正在重算：差异数与对齐度可能变化', 'warn')
              void runDetail(true)
            }}
            disabled={detailMutation.isPending}
          >
            <RefreshCw size={14} />
            重算一次
          </button>
        )}
      </div>

      {hasResult ? (
        <div className="cmp-detail">
          {/* 结论先行：先给总体结论与对齐度语义，再给细节 */}
          <div className="card cmp-conclusion-card">
            <div className="cmp-conclusion-head">
              <span className="lbl">对比结论</span>
              <div className="sum-actions">
                <button
                  className="btn sm primary"
                  disabled={!detail!.conclusion}
                  onClick={() => void onCopyConclusion()}
                >
                  <Copy size={13} />
                  {copied ? '已复制结论' : '复制结论'}
                </button>
                <button
                  className="btn sm"
                  disabled={!detail!.conclusion}
                  onClick={() => void onInsertChapter()}
                  title="整理为可直接粘进论文第二章的 Markdown 草稿"
                >
                  <FileText size={13} />
                  插入到第二章
                </button>
              </div>
            </div>
            <div className="cmp-conclusion-body">
              {splitConclusion(detail!.conclusion).length > 0 ? (
                splitConclusion(detail!.conclusion).map((p, i) => (
                  <p key={i}>
                    <RichText text={p} />
                  </p>
                ))
              ) : (
                <p className="cmp-muted">暂无总体结论</p>
              )}
            </div>
            <AlignmentOverview alignment={alignment} />
          </div>

          {/* P-03 维度对齐表：整宽展示，窄屏横向滚动；单元格 clamp+展开 */}
          {detail!.matrix && detail!.matrix.length > 0 ? (
            <div className="card cmp-table-card">
              <div className="cmp-card-head">
                <b>维度对齐表</b>
                <span className="cmp-card-sub">差异行橙色标出 · 长文单元格可展开</span>
              </div>
              <div className="cmp-table-scroll">
                <table className="cmp-table">
                  <thead>
                    <tr>
                      <th className="cmp-dim-col">对比维度</th>
                      {detail!.docs.map((doc) => (
                        <th key={doc.doc_id} title={doc.doc_name}>
                          <span className="cmp-th-name">{shortDocName(doc.doc_name)}</span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {detail!.matrix.map((row: ComparisonMatrixRow) => {
                      const rowConflict = row.cells.some((c) => c.conflict)
                      return (
                        <tr key={row.dimension} className={rowConflict ? 'conflict-row' : ''}>
                          <th className="cmp-dim-col">{row.dimension}</th>
                          {row.cells.map((cell) => (
                            <MatrixCell
                              key={cell.doc_id}
                              cell={cell}
                              onCite={(docId, chunkId) => setActiveCite({ docId, chunkId })}
                            />
                          ))}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <div className="card cmp-empty-block">本记录未保存对齐表（旧记录降级展示）</div>
          )}

          {/* P-04 差异卡 / 回退旧列表 */}
          <div className="cmp-diff-section">
            <div className="cmp-section-head">
              <span className="eyebrow">CONFLICT & GAP</span>
              <span className="cmp-section-line" />
              <span className="cmp-section-count">
                {diffCards.length > 0 ? `${diffCards.length} 处差异 · 均附原文` : `${detail!.differences.length} 处差异`}
              </span>
            </div>
            {diffCards.length > 0 ? (
              <div className="diff-cards">
                {diffCards.map((card, i) => {
                  const meta = CARD_CATEGORY_META[card.category] ?? CARD_CATEGORY_META.method
                  return (
                    <div className="diff" key={i}>
                      <div className="diff-top">
                        <span className={meta.cls}>{meta.label}</span>
                        <b>{card.title}</b>
                      </div>
                      <ClampText lines={3} className="diff-clamp">
                        <p>
                          <RichText text={card.detail} />
                        </p>
                      </ClampText>
                      {card.citations.length > 0 && (
                        <div className="srcs">
                          {card.citations.map((c, ci) => (
                            <button
                              key={ci}
                              className="cite"
                              onClick={() => setActiveCite({ docId: c.doc_id, chunkId: '' })}
                            >
                              {ci + 1}
                            </button>
                          ))}
                          <span className="cite-note">
                            {card.doc_ids
                              .map((id) => shortDocName(detail!.docs.find((d) => d.doc_id === id)?.doc_name ?? id))
                              .join(' · ')}
                          </span>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            ) : detail!.differences.length > 0 ? (
              <ul className="cmp-diff-list">
                {detail!.differences.map((d, i) => (
                  <li key={i}>
                    <span className="diff-dot" />
                    {d}
                  </li>
                ))}
              </ul>
            ) : (
              <div className="ev-empty">暂无标注差异</div>
            )}
          </div>

          {/* 逐文档证据（左右对照，联动定位） */}
          <div className="cmp-doc-columns">
            {detail!.docs.map((doc) => (
              <div className="cmp-doc" key={doc.doc_id}>
                <div className="cmp-doc-head">
                  <span className="cmp-doc-name" title={doc.doc_name}>{shortDocName(doc.doc_name)}</span>
                  <span className="cmp-doc-count">{doc.evidence_count} 段证据</span>
                </div>
                <ClampText lines={3} className="cmp-doc-summary-clamp">
                  <div className="cmp-doc-summary">{doc.summary}</div>
                </ClampText>
                {doc.found ? (
                  <div className="ev-list">
                    {doc.evidences.map((ev) => (
                      <div
                        className={`ev-card${activeCite && activeCite.docId === doc.doc_id && (!activeCite.chunkId || activeCite.chunkId === ev.chunk_id) ? ' active' : ''}`}
                        key={ev.chunk_id}
                      >
                        <div className="ev-meta">
                          <span className="ev-page">p.{ev.page_start ?? ev.page_end ?? '—'}</span>
                          <span className="ev-path" title={ev.section_path || ev.section_title || ''}>{ev.section_path || ev.section_title || '未标注章节'}</span>
                          <span className="ev-score">相关度 {ev.score != null ? ev.score.toFixed(2) : '—'}</span>
                        </div>
                        <ClampText lines={4} className="ev-clamp">
                          <div className="ev-text">{ev.text}</div>
                        </ClampText>
                        <div className="ev-foot">
                          {fileUrl(ev) && (
                            <a className="ev-link" href={fileUrl(ev) ?? '#'} target="_blank" rel="noopener noreferrer">
                              <Link2 size={12} />
                              打开原文（{pageLabel(ev)}）
                            </a>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="ev-empty">该文档在本题下未检索到有效证据</div>
                )}
              </div>
            ))}
          </div>
        </div>
      ) : precheck.status === 'refused' ? (
        <div className="cmp-refuse">
          <div className="cmp-refuse-head">
            <span className="cmp-refuse-ico">
              <ShieldAlert size={18} />
            </span>
            <div>
              <span className="eyebrow">COMPARABILITY · 可比性预检</span>
              <h2 className="cmp-refuse-title">所选文档不适合直接对比</h2>
              <p className="cmp-refuse-reason">{precheck.reason}</p>
            </div>
          </div>
          <div className="cmp-signals">
            {signalRows.map((row) => (
              <div className="sig-row" key={row.key}>
                <span className="sig-label">{row.label}</span>
                <span className="sig-track">
                  <i style={{ width: `${row.value == null ? 0 : Math.round(row.value * 100)}%` }} />
                </span>
                <span className="sig-value">{formatSignalValue(row.value)}</span>
              </div>
            ))}
          </div>
          <div className="cmp-refuse-meta">
            <span>合成分 <b>{precheck.score?.toFixed(4) ?? '—'}</b></span>
            <span className="cmp-refuse-sep" />
            <span>阈值 <b>{precheck.threshold?.toFixed(4) ?? '—'}</b></span>
          </div>
          {degradedNote && <div className="cmp-refuse-degraded">{degradedNote}</div>}
          <div className="cmp-refuse-actions">
            <button className="btn primary" onClick={() => navigate('/library')}>
              换一篇试试
            </button>
            <button className="btn cmp-refuse-force" onClick={() => void runCompare(true)}>
              强制查看对比详情
            </button>
          </div>
        </div>
      ) : precheckError ? (
        <div className="cmp-error">
          <div className="cmp-error-title">{precheckError.title}</div>
          <p>{precheckError.message}</p>
          <button className="btn sm" onClick={() => void runCompare()}>
            <RefreshCw size={13} />
            重试
          </button>
        </div>
      ) : detailError ? (
        <div className="cmp-error">
          <div className="cmp-error-title">对比详情请求失败</div>
          <p>{detailError}</p>
          <button className="btn sm" onClick={() => void runDetail()}>
            <RefreshCw size={13} />
            重试
          </button>
        </div>
      ) : busy ? (
        <CompareProgress stage={precheck.status === 'pending' ? 'precheck' : 'generate'} />
      ) : (
        <div className="placeholder-grid">
          {PLACEHOLDERS.map((ph) => (
            <div className="placeholder-card" key={ph.title}>
              <div className="ph-ico">{ph.icon}</div>
              <b>{ph.title}</b>
              <span>{ph.desc}</span>
            </div>
          ))}
        </div>
      )}

      {/* P-08 历史对比列表 */}
      </div>
      <HistoryList items={historyQuery.data ?? []} activeId={restoringId} onOpen={openHistory} />
    </section>
  )
}

/** 历史对比列表：文档名 · 维度数 · 对齐分 · 时间；点击回读还原整页 */
function HistoryList({
  items,
  activeId,
  onOpen,
}: {
  items: CompareSummary[]
  activeId: string | null
  onOpen: (id: string) => void
}) {
  if (items.length === 0) return null
  return (
    <div className="cmp-history">
      <div className="cmp-section-head">
        <History size={14} />
        <span className="eyebrow">HISTORY · 历史对比</span>
        <span className="cmp-section-line" />
      </div>
      <div className="cmp-history-list">
        {items.map((item) => (
          <button
            key={item.id}
            className={`cmp-history-item${activeId === item.id ? ' on' : ''}`}
            onClick={() => onOpen(item.id)}
          >
            <span className="cmp-history-docs">
              {(item.doc_names ?? []).length > 0 ? (item.doc_names ?? []).join('、') : item.doc_ids.join('、')}
            </span>
            <span className="cmp-history-meta">
              {item.dimensions.length} 项维度
              {item.alignment_score != null && ` · 对齐 ${Math.round(item.alignment_score * 100)}%`}
              {item.created_at && ` · ${formatTime(item.created_at)}`}
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}

function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}
