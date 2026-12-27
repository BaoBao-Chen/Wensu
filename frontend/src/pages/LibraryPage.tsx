import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  BookOpen,
  ChevronDown,
  Columns2,
  Copy,
  Download,
  File,
  FileText,
  Filter,
  Grid3x3,
  List,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import {
  streamDocumentJob,
  uploadDocuments,
  useChapters,
  useDeleteDocument,
  useDocuments,
  useHealth,
  useOcrCloud,
  useOcrStatus,
  useReparseDocument,
  useStats,
  useTriggerOcr,
} from '@/api/queries'
import { streamOcrJob, triggerOcr } from '@/api/ocr'
import { API_BASE, request } from '@/api/http'
import {
  cancelJob,
  exportChapter,
  exportDocument,
  getPrefs,
  patchDocument,
  rebuildIndex,
  putPrefs,
} from '@/api/documents'
import { streamSummary, type SummaryOut } from '@/api/summaries'
import { ConfirmButton } from '@/components/ui/ConfirmButton'
import { ACCEPT_ATTR, DEFAULT_MAX_UPLOAD_MB, validateUploadFiles } from '@/lib/uploadValidation'
import { copyText } from '@/lib/download'
import { useUiStore, MAX_COMPARE_DOCS } from '@/store/uiStore'
import { toast } from '@/store/toastStore'
import {
  buildLibrarySearchParams,
  isPdfDoc,
  normalizeOrder,
  parsePageParam,
  segIndexForStatus,
  totalPagesFor,
} from '@/lib/libraryPlanFixes'
import type {
  ChapterNode,
  DocCategory,
  DocumentSummary,
  DocStatus,
  OcrDocStatus,
} from '@/api/types'
import { formatRelativeTime } from '@/lib/utils'
import { flattenTree, findChapter, chapterId, chapterPageLabel } from '@/lib/chapters'
import { SummaryText } from '@/components/SummaryText'
import {
  createJobState,
  reduceJobEvent,
  stageLabel,
  type JobState,
} from '@/lib/uploadJob'
import { isOcrBranch, ocrButtonState } from '@/lib/ocr'
import type { SseFrame } from '@/api/sse'
import '@/styles/ocr-card.css'
import '@/styles/library.css'

const SEGS: { label: string; status: DocStatus | undefined }[] = [
  { label: '全部', status: undefined },
  { label: '已解析', status: 'indexed' },
  { label: '待 OCR', status: 'needs_ocr' },
  { label: '解析中', status: 'parsing' },
  { label: '失败', status: 'failed' },
]

const PAGE_SIZE = 10

type JobKind = 'upload' | 'reparse' | 'ocr' | 'rebuild'

interface LibJob extends JobState {
  kind: JobKind
  files?: File[]
}

const CATEGORY_LABEL: Record<DocCategory, string> = {
  primary: '主文档',
  compare: '对比文献',
  reference: '参考文献',
}

function docPill(doc: DocumentSummary): { cls: string; text: string } {
  switch (doc.status) {
    case 'indexed':
      return { cls: 'jade', text: '已解析' }
    case 'needs_ocr':
      return { cls: 'gray', text: '扫描件 · 待 OCR' }
    case 'ocr_running':
      return { cls: 'orange', text: `OCR 中 ${doc.progress}%` }
    case 'ocr_failed':
      return { cls: 'red', text: 'OCR 失败' }
    case 'failed':
      return { cls: 'red', text: '解析失败' }
    default:
      return { cls: 'orange', text: `解析中 ${doc.progress}%` }
  }
}

const IN_FLIGHT: DocStatus[] = ['pending', 'parsing', 'cleaning', 'chunking', 'embedding', 'ocr_running']

function isInFlight(doc: DocumentSummary | null | undefined): boolean {
  if (!doc) return false
  return IN_FLIGHT.includes(doc.status)
}

/** 任务卡阶段 → 展示文案（补取消态） */
function jobStageText(job: LibJob): string {
  if (job.stage === 'cancelled') return '已取消'
  return stageLabel(job.stage)
}

export function LibraryPage() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()

  // Q-12：页码进 URL（?page=），刷新 / 前进后退都保持同一页；非法/越界页码由下方 effect 钳制回落
  const SEG_STATUSES = SEGS.map((s) => s.status)
  const rawPage = parsePageParam(searchParams.get('page'))
  const initialSeg = segIndexForStatus(
    (searchParams.get('seg') ?? undefined) as DocStatus | undefined,
    SEG_STATUSES,
  )
  const [seg, setSeg] = useState(initialSeg)
  const [keyword, setKeyword] = useState(searchParams.get('keyword') ?? '')
  const [page, setPage] = useState(rawPage ?? 1)
  const [order, setOrder] = useState<'asc' | 'desc'>(normalizeOrder(searchParams.get('order')))
  const [view, setView] = useState<'grid' | 'list'>('list')
  /** Q-08：从 ⌘K 命中文档跳进来时，高亮 + 滚动到该卡片 */
  const [flashDocId, setFlashDocId] = useState<string | null>(null)

  const gotoPage = (next: number) => {
    setPage(next)
    setSearchParams(
      (prev) => {
        const params = new URLSearchParams(prev)
        if (next <= 1) params.delete('page')
        else params.set('page', String(next))
        return params
      },
      { replace: true },
    )
  }

  // M-023：?page=abc / -1 等非法参数 → replace 清洗掉，地址栏不留脏参数（界面已按第 1 页渲染）
  useEffect(() => {
    const raw = searchParams.get('page')
    if (raw != null && parsePageParam(raw) == null) {
      setSearchParams(
        (prev) => {
          const params = new URLSearchParams(prev)
          params.delete('page')
          return params
        },
        { replace: true },
      )
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // M-060：关键词 / 分段 / 排序方向同步进 URL（replace，不堆历史栈）；保留 ?doc= 等既有参数
  useEffect(() => {
    setSearchParams(
      (prev) =>
        buildLibrarySearchParams(prev, {
          keyword,
          segStatus: SEG_STATUSES[seg],
          order,
          resetPage: false,
        }),
      { replace: true },
    )
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keyword, seg, order])

  const selectedDocId = useUiStore((s) => s.selectedDocId)
  const selectDoc = useUiStore((s) => s.selectDoc)
  const compareDocIds = useUiStore((s) => s.compareDocIds)
  const addToCompare = useUiStore((s) => s.addToCompare)
  const removeFromCompare = useUiStore((s) => s.removeFromCompare)

  const health = useHealth()
  const maxMb = health.data?.max_upload_size_mb ?? DEFAULT_MAX_UPLOAD_MB

  const { data: envelope, isLoading, isError } = useDocuments({
    query: keyword || undefined,
    status: SEGS[seg].status,
    page,
    pageSize: PAGE_SIZE,
    order,
  })
  const docs = envelope?.items ?? []
  const total = envelope?.total ?? 0

  // M-023：拿到后端 total 后，把越界页码钳制回最后一页（replace 清洗 URL），
  // 避免 ?page=999999 这类越界请求落到空页后显示误导性「先上传文档」且分页器消失
  useEffect(() => {
    if (isLoading) return
    const tp = totalPagesFor(total, PAGE_SIZE)
    if (page > tp) gotoPage(tp)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading, total, page])
  // 第四块「已完成解析」分子取全局已解析总数（不受当前筛选 / 分页影响）
  const { data: indexedEnvelope } = useDocuments({ status: 'indexed', pageSize: 1 })

  const { data: stats } = useStats()
  const { data: chapters } = useChapters(selectedDocId)
  const deleteMutation = useDeleteDocument()
  const reparseMutation = useReparseDocument()
  const triggerOcrMutation = useTriggerOcr()
  const { data: ocrStatus } = useOcrStatus()
  const { data: ocrCloud } = useOcrCloud()

  const ocrMap = ocrStatus?.items ?? {}
  const cloudAvailable = ocrCloud?.available ?? null
  const cloudReason = ocrCloud?.reason ?? ''

  const [jobs, setJobs] = useState<LibJob[]>([])
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null)

  // 视图偏好（L-10）：挂载读取，切换即写库
  const { data: prefs } = useQuery({ queryKey: ['prefs'], queryFn: getPrefs })
  useEffect(() => {
    if (prefs?.view) setView(prefs.view)
  }, [prefs?.view])

  const fileRef = useRef<HTMLInputElement>(null)
  const dropRef = useRef<HTMLDivElement>(null)
  const abortRef = useRef<Map<string, { abort: () => void }>>(new Map())
  const summaryAbortRef = useRef<{ abort: () => void } | null>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const dragDepth = useRef(0)

  // 摘要流式状态
  const [genScope, setGenScope] = useState<'document' | 'chapter' | null>(null)
  const [chapterProgress, setChapterProgress] = useState<{ index: number; total: number; title?: string } | null>(null)
  const [documentSummary, setDocumentSummary] = useState<SummaryOut | null>(null)
  const [chapterSummary, setChapterSummary] = useState<SummaryOut | null>(null)
  const [summaryError, setSummaryError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  // 内联改名（L-18）
  const [renameId, setRenameId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [renameError, setRenameError] = useState<string | null>(null)

  const selected = docs.find((d) => d.doc_id === selectedDocId) ?? null
  const selectedOcr = selected ? ocrMap[selected.doc_id] : undefined
  const inFlight = isInFlight(selected)

  // —— 跨域 state：autoUpload / intent=upload 打开选择器；focus=chapters 聚焦右栏；?doc= 定位 ——
  const state = (location.state ?? {}) as {
    autoUpload?: boolean
    focus?: string
    intent?: string
  }
  const stateConsumed = useRef(false)

  /**
   * Q-08：定位到指定文档 —— ⌘K 搜到的文档可能在别的分页里，
   * 先按当前排序把全量列表扫一遍算出它落在第几页，再翻页；
   * 选中与高亮等目标页数据渲染完成后再做（见下面 pendingLocateRef 的 effect）。
   */
  const pendingLocateRef = useRef<string | null>(null)
  const locateDocument = async (docId: string) => {
    setSeg(0)
    setKeyword('')
    pendingLocateRef.current = docId
    try {
      const collected: DocumentSummary[] = []
      let totalCount = 0
      for (let p = 1; p <= 30; p += 1) {
        const res = await request<{ items: DocumentSummary[]; total: number }>('/documents', {
          query: { page: p, page_size: 100, order },
        })
        const items = res.items ?? []
        collected.push(...items)
        totalCount = res.total ?? collected.length
        if (items.length === 0 || collected.length >= totalCount) break
      }
      const idx = collected.findIndex((d) => d.doc_id === docId)
      const target = idx >= 0 ? Math.floor(idx / PAGE_SIZE) + 1 : 1
      setPage(target)
      // 一次写入同时落页码 + 消费掉 ?doc=（分两次改会把 doc 又写回地址栏）
      setSearchParams(
        (prev) => {
          const params = new URLSearchParams(prev)
          params.delete('doc')
          if (target <= 1) params.delete('page')
          else params.set('page', String(target))
          return params
        },
        { replace: true },
      )
    } catch {
      // 定位失败不阻断：目标文档可能已在当前页，下面照样按 id 找卡片
    }
  }

  useEffect(() => {
    if (stateConsumed.current) return
    stateConsumed.current = true
    const wantUpload = Boolean(state.autoUpload) || state.intent === 'upload'
    if (wantUpload) {
      window.setTimeout(() => fileRef.current?.click(), 60)
    }
    if (state.focus === 'chapters') {
      window.setTimeout(() => panelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 80)
    }
    // 用完清掉 state，避免刷新重复触发；?doc= 由下面的专用 effect 统一处理
    // M-023：顺带清掉非法 ?page=（abc/-1），避免脏参数残留在地址栏
    const cleanedParams = new URLSearchParams(searchParams)
    if (parsePageParam(cleanedParams.get('page')) == null) cleanedParams.delete('page')
    navigate({ pathname: '/library', search: cleanedParams.toString() }, { replace: true, state: {} })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /**
   * Q-08：⌘K 命中文档后跳的是 /library?doc=xxx。
   * 如果用户本来就在文档库页，组件不会重新挂载，上面的首帧 effect 不会跑，
   * 所以这里专门盯 ?doc= 参数，出现一次就定位一次（并立刻把参数消费掉）。
   */
  const lastLocatedRef = useRef<string | null>(null)
  useEffect(() => {
    const docParam = searchParams.get('doc')
    if (!docParam || lastLocatedRef.current === docParam) return
    lastLocatedRef.current = docParam
    void locateDocument(docParam)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams])

  // Q-08：目标页渲染出来后选中 + 高亮（与"默认选中第一篇"合并成同一个 effect，
// 否则两个 effect 抢着改 selectedDocId，高亮的文档会被默认选中顶掉）
  useEffect(() => {
    if (docs.length === 0) return
    const target = pendingLocateRef.current
    if (target) {
      if (!docs.some((d) => d.doc_id === target)) return // 还没翻到那一页
      pendingLocateRef.current = null
      selectDoc(target)
      setFlashDocId(target)
      return
    }
    if (selected) return
    const firstIndexed = docs.find((d) => d.status === 'indexed') ?? docs[0]
    selectDoc(firstIndexed.doc_id)
  }, [docs, selected, selectDoc])

  useEffect(() => {
    if (!flashDocId) return
    const scrollTimer = window.setTimeout(() => {
      const el = document.querySelector(`[data-doc-id="${flashDocId}"]`)
      el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 120)
    const clearTimer = window.setTimeout(() => setFlashDocId(null), 5000)
    return () => {
      window.clearTimeout(scrollTimer)
      window.clearTimeout(clearTimer)
    }
  }, [flashDocId, docs])

  // 切换文档时中断未结束的摘要流
  useEffect(() => {
    summaryAbortRef.current?.abort()
    summaryAbortRef.current = null
    setChapterSummary(null)
    setDocumentSummary(null)
    setChapterProgress(null)
    setSummaryError(null)
  }, [selectedDocId])

  // 卸载时中断所有任务流与摘要流
  useEffect(() => {
    const aborts = abortRef.current
    return () => {
      aborts.forEach((c) => c.abort())
      aborts.clear()
      summaryAbortRef.current?.abort()
    }
  }, [])

  const attachJobStream = (jobId: string, stream: 'job' | 'ocr') => {
    const client = stream === 'ocr' ? streamOcrJob(jobId, handlers(jobId)) : streamDocumentJob(jobId, handlers(jobId))
    abortRef.current.set(jobId, client)

    function handlers(target: string) {
      let stageRefreshed = false
      return {
        onEvent: (frame: SseFrame) => {
          setJobs((prev) =>
            prev.map((j) =>
              j.jobId === target ? { ...reduceJobEvent(j, frame), kind: j.kind, files: j.files } : j,
            ),
          )
          if (frame.event === 'stage' && !stageRefreshed) {
            stageRefreshed = true
            void queryClient.invalidateQueries({ queryKey: ['documents'] })
            // Q-10：上传/解析一进阶段就刷新头部统计，避免「传完了数字还是旧的」
            void queryClient.invalidateQueries({ queryKey: ['stats'] })
          }
          if (frame.event === 'done' || frame.event === 'error' || frame.event === 'cancelled') {
            void queryClient.invalidateQueries({ queryKey: ['documents'] })
            void queryClient.invalidateQueries({ queryKey: ['documents', 'ocr-status'] })
            void queryClient.invalidateQueries({ queryKey: ['stats'] })
          }
        },
        onError: (err: Error) =>
          setJobs((prev) =>
            prev.map((j) =>
              j.jobId === target
                ? { ...j, phase: 'failed', error: err instanceof Error ? err.message : '任务读取失败' }
                : j,
            ),
          ),
      }
    }
  }

  const addJob = (job: LibJob) => setJobs((prev) => [job, ...prev])

  const onTriggerOcr = async (doc: DocumentSummary) => {
    try {
      const h = await triggerOcrMutation.mutateAsync({ docId: doc.doc_id })
      addJob({ ...createJobState(h.job_id, doc.doc_name, doc.doc_id), kind: 'ocr' })
      attachJobStream(h.job_id, 'ocr')
    } catch (err) {
      addJob({
        jobId: `ocr-${doc.doc_id}`,
        docId: doc.doc_id,
        filename: doc.doc_name,
        phase: 'failed',
        stage: 'pending',
        progress: 0,
        message: null,
        error: err instanceof Error ? err.message : 'OCR 触发失败',
        kind: 'ocr',
      })
    }
  }

  const onFiles = async (files: File[]) => {
    if (files.length === 0) return
    const { ok, rejected } = validateUploadFiles(files, maxMb)
    rejected.forEach((r, i) => {
      addJob({
        jobId: `reject-${Date.now()}-${i}`,
        docId: null,
        filename: r.name,
        phase: 'failed',
        stage: 'pending',
        progress: 0,
        message: null,
        error: r.reason,
        kind: 'upload',
      })
    })
    if (ok.length === 0) return
    try {
      const handles = await uploadDocuments(ok)
      // Q-10：受理成功即刷新列表与头部统计（此时 documents 行已落库）
      void queryClient.invalidateQueries({ queryKey: ['documents'] })
      void queryClient.invalidateQueries({ queryKey: ['stats'] })
      handles.forEach((h, i) => {
        const filename = h.filename ?? ok[i]?.name ?? '未命名文档'
        if (!h.job_id || h.status === 'failed') {
          addJob({
            jobId: h.job_id || `upload-${Date.now()}-${i}`,
            docId: h.doc_id,
            filename,
            phase: 'failed',
            stage: 'pending',
            progress: 0,
            message: null,
            error: h.error ?? '上传受理失败',
            kind: 'upload',
            files: ok,
          })
          return
        }
        addJob({ ...createJobState(h.job_id, filename, h.doc_id), kind: 'upload', files: ok })
        attachJobStream(h.job_id, 'job')
      })
    } catch (err) {
      addJob({
        jobId: `upload-${Date.now()}`,
        docId: null,
        filename: ok.map((f) => f.name).join('、'),
        phase: 'failed',
        stage: 'pending',
        progress: 0,
        message: null,
        error: err instanceof Error ? err.message : '上传失败',
        kind: 'upload',
        files: ok,
      })
    }
  }

  const onReparse = async (doc: DocumentSummary) => {
    try {
      const h = await reparseMutation.mutateAsync({ docId: doc.doc_id })
      addJob({ ...createJobState(h.job_id, doc.doc_name, doc.doc_id), kind: 'reparse' })
      attachJobStream(h.job_id, 'job')
    } catch (err) {
      addJob({
        jobId: `reparse-${doc.doc_id}`,
        docId: doc.doc_id,
        filename: doc.doc_name,
        phase: 'failed',
        stage: 'pending',
        progress: 0,
        message: null,
        error: err instanceof Error ? err.message : '重新解析失败',
        kind: 'reparse',
      })
    }
  }

  const onRebuild = async () => {
    try {
      const res = await rebuildIndex()
      addJob({ ...createJobState(res.job_id, '重建索引', null), kind: 'rebuild' })
      attachJobStream(res.job_id, 'job')
    } catch (err) {
      toast(err instanceof Error ? err.message : '重建索引失败', 'error')
    }
  }

  const onCancelJob = async (job: LibJob) => {
    if (!job.jobId || job.stage === 'cancelled') return
    try {
      await cancelJob(job.jobId)
    } catch {
      // 任务已结束时后端 409，前端按终态展示即可
    }
    setJobs((prev) =>
      prev.map((j) =>
        j.jobId === job.jobId
          ? { ...j, stage: 'cancelled', phase: 'failed', error: '任务已被取消' }
          : j,
      ),
    )
  }

  const retryJob = async (job: LibJob) => {
    setJobs((prev) => prev.filter((j) => j.jobId !== job.jobId))
    if (job.kind === 'upload') {
      if (!job.files?.length) {
        toast('原文件已不可用，请重新选择文件', 'error')
        return
      }
      await onFiles(job.files)
      return
    }
    if (!job.docId) return
    const doc = docs.find((d) => d.doc_id === job.docId)
    if (!doc) return
    if (job.kind === 'reparse') await onReparse(doc)
    else if (job.kind === 'ocr') await onTriggerOcr(doc)
    else if (job.kind === 'rebuild') await onRebuild()
  }

  const onDelete = (doc: DocumentSummary) => {
    deleteMutation.mutate(
      { docId: doc.doc_id },
      {
        onSuccess: () => {
          // 删除后若当前页变空 / 越界，统一由 totalPages 钳制 effect 回落到合法页（M-023）
          void queryClient.invalidateQueries({ queryKey: ['documents'] })
          void queryClient.invalidateQueries({ queryKey: ['stats'] })
        },
      },
    )
  }

  const toggleChapter = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const openChapter = (node: ChapterNode) => {
    setActiveChapterId(chapterId(node))
    const pageNo = node.page_start ?? node.page_end
    if (!selected?.doc_id) return
    const url = `${API_BASE}/documents/${encodeURIComponent(selected.doc_id)}/file${
      pageNo != null ? `#page=${pageNo}` : ''
    }`
    // M-007：仅 PDF 允许新窗口内联预览；非 PDF（docx/md/html/htm…）一律走附件下载，
    // 即使后端响应头尚未收紧，前端也不会在本站源上下文内渲染 HTML 原件
    if (isPdfDoc(selected.file_type, selected.filename, selected.doc_name)) {
      window.open(url, '_blank', 'noopener,noreferrer')
      return
    }
    const a = document.createElement('a')
    a.href = url
    a.download = selected.doc_name || 'document'
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
  }

  // —— 摘要生成（L-02 全文 / L-03 本章） ——
  const summaryHandlers = (scope: 'document' | 'chapter') => ({
    onStarted: () => setGenScope(scope),
    onCacheHit: () => undefined,
    onChapterStarted: (c: { index: number; total: number; title?: string }) =>
      setChapterProgress({ index: c.index, total: c.total, title: c.title }),
    onChapterDone: (c: { index: number; total: number; title?: string }) =>
      setChapterProgress({ index: c.index, total: c.total, title: c.title }),
    onDone: (out: SummaryOut) => {
      if (scope === 'document') setDocumentSummary(out)
      else setChapterSummary(out)
      setGenScope(null)
      setChapterProgress(null)
      setSummaryError(null)
      void queryClient.invalidateQueries({ queryKey: ['chapters', selectedDocId] })
      void queryClient.invalidateQueries({ queryKey: ['summaries', selectedDocId] })
    },
    onError: (err: Error) => {
      setGenScope(null)
      setChapterProgress(null)
      setSummaryError(err.message)
      toast(err.message, 'error')
    },
  })

  const generateDocumentSummary = async () => {
    if (!selected || genScope) return
    summaryAbortRef.current?.abort()
    setSummaryError(null)
    const client = streamSummary(selected.doc_id, { scope: 'document' }, summaryHandlers('document'))
    summaryAbortRef.current = client
  }

  const activeChapter = activeChapterId ? findChapter(chapters ?? [], activeChapterId) : null

  const chapterSummaryText = activeChapter?.summary ?? chapterSummary?.summary ?? null
  const chapterSummaryLoading = genScope === 'chapter'

  const chapterGenerateDisabled = useMemo(() => {
    if (!selected) return { disabled: true, reason: '请先选择文档' }
    if (selected.status !== 'indexed') return { disabled: true, reason: '文档解析完成后可生成章节摘要' }
    if (!activeChapter) return { disabled: true, reason: '请先选择章节' }
    if (!activeChapter.section_id) return { disabled: true, reason: '该节点不支持章节摘要' }
    return { disabled: false, reason: '' }
  }, [selected, activeChapter])

  const generateChapterSummary = async () => {
    if (!selected || !activeChapter || chapterGenerateDisabled.disabled || genScope) return
    summaryAbortRef.current?.abort()
    setSummaryError(null)
    const client = streamSummary(
      selected.doc_id,
      { scope: 'chapter', section_id: activeChapter.section_id },
      summaryHandlers('chapter'),
    )
    summaryAbortRef.current = client
  }

  const onCopyChapter = async () => {
    if (!chapterSummaryText) return
    const ok = await copyText(chapterSummaryText)
    if (ok) {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    }
  }

  const onExportChapter = async () => {
    if (!selected || !activeChapter) return
    try {
      await exportChapter(selected.doc_id, chapterId(activeChapter), 'md')
    } catch (err) {
      toast(err instanceof Error ? err.message : '导出本章失败', 'error')
    }
  }

  const onExportDocument = async () => {
    if (!selected) return
    try {
      await exportDocument(selected.doc_id, 'md')
    } catch (err) {
      toast(err instanceof Error ? err.message : '导出文档失败', 'error')
    }
  }

  // —— 分类（L-17） / 改名（L-18） ——
  const onChangeCategory = async (doc: DocumentSummary, category: DocCategory | null) => {
    try {
      await patchDocument(doc.doc_id, { category })
      void queryClient.invalidateQueries({ queryKey: ['documents'] })
    } catch (err) {
      toast(err instanceof Error ? err.message : '分类更新失败', 'error')
    }
  }

  const startRename = (doc: DocumentSummary) => {
    setRenameId(doc.doc_id)
    setRenameDraft(doc.doc_name)
    setRenameError(null)
  }

  const submitRename = async (doc: DocumentSummary) => {
    const next = renameDraft.trim()
    if (!next) {
      setRenameError('文档名不能为空')
      return
    }
    if (next.length > 100) {
      setRenameError('文档名不能超过 100 字')
      return
    }
    try {
      await patchDocument(doc.doc_id, { title: next })
      void queryClient.invalidateQueries({ queryKey: ['documents'] })
      setRenameId(null)
    } catch (err) {
      setRenameError(err instanceof Error ? err.message : '重命名失败')
    }
  }

  const onCompare = (doc: DocumentSummary) => {
    if (compareDocIds.includes(doc.doc_id)) {
      removeFromCompare(doc.doc_id)
      toast(`已移出对比（当前 ${compareDocIds.length - 1}/${MAX_COMPARE_DOCS} 篇）`, 'warn')
      return
    }
    // M-048：达上限时 store 已自动拦截，这里给出明确提示；不强制跳页，留在库内连续勾选
    if (compareDocIds.length >= MAX_COMPARE_DOCS) {
      toast(`最多选择 ${MAX_COMPARE_DOCS} 篇文档`, 'warn')
      return
    }
    addToCompare(doc.doc_id)
    toast(`已加入对比（当前 ${compareDocIds.length + 1}/${MAX_COMPARE_DOCS} 篇）`, 'ok')
  }

  const flatChapters = flattenTree(chapters ?? [], collapsed)
  const indexedCount = indexedEnvelope?.total ?? 0
  const chapterBadge = selected?.chapters ?? chapters?.length ?? 0

  const totalPages = totalPagesFor(total, PAGE_SIZE)
  const hasFilters = keyword.trim() !== '' || seg !== 0

  const clearFilters = () => {
    setSeg(0)
    setKeyword('')
    gotoPage(1)
  }

  return (
    <section className="view">
      <div className="page-head">
        <div>
          <span className="eyebrow">Documents · 毕设资料</span>
          <h1 className="page-title">文档库</h1>
          <p className="page-sub">
            上传后的文档会自动完成版面还原、章节识别与向量化，解析结果可直接用于问答与对比。
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          {/* Q-11：重建索引是重活（重跑向量化），先两次确认再执行 */}
          <ConfirmButton
            className="btn"
            title="重建索引：对全部已解析文档重跑切块与向量化，耗时较长"
            label={
              <>
                <RefreshCw size={16} />
                重建索引
              </>
            }
            confirmLabel="确认重建（较慢）"
            onConfirm={() => void onRebuild()}
          />
          <button className="btn primary" onClick={() => fileRef.current?.click()}>
            <Upload size={16} />
            批量上传
          </button>
        </div>
      </div>

      <div className="stats">
        <div className="stat">
          <b>{stats?.documents ?? '—'}</b>
          <span>篇文档</span>
          <i className="bar" style={{ width: '82%' }} />
        </div>
        <div className="stat">
          <b>{stats?.chapters ?? '—'}</b>
          <span>个章节</span>
          <i className="bar" style={{ width: '64%' }} />
        </div>
        <div className="stat">
          <b>{stats?.chunks != null ? stats.chunks.toLocaleString('en-US') : '—'}</b>
          <span>向量片段</span>
          <i className="bar" style={{ width: '46%' }} />
        </div>
        <div className="stat">
          <b>
            {isLoading ? '—' : `${indexedCount} / ${total}`}
          </b>
          <span>已完成解析</span>
          <i className="bar" style={{ width: '75%' }} />
        </div>
      </div>

      <div
        ref={dropRef}
        className={`dropzone${dragDepth.current > 0 ? ' dragover' : ''}`}
        onDragEnter={(e) => {
          e.preventDefault()
          dragDepth.current += 1
          dropRef.current?.classList.add('dragover')
        }}
        onDragOver={(e) => e.preventDefault()}
        onDragLeave={() => {
          dragDepth.current = Math.max(0, dragDepth.current - 1)
          if (dragDepth.current === 0) dropRef.current?.classList.remove('dragover')
        }}
        onDrop={(e) => {
          e.preventDefault()
          dragDepth.current = 0
          dropRef.current?.classList.remove('dragover')
          const files = Array.from(e.dataTransfer?.files ?? [])
          void onFiles(files)
        }}
      >
        <div className="dz-ico">
          <Upload size={22} />
        </div>
        <div className="dz-txt">
          <h4>
            把 PDF / Word 拖到这里，或{' '}
            <span
              style={{ color: 'var(--orange-d)', cursor: 'pointer' }}
              onClick={() => fileRef.current?.click()}
            >
              选择文件
            </span>
          </h4>
          <p>
            单文件 ≤ {maxMb} MB，支持批量 · 自动识别<b>目录、图表、公式</b>与页眉页脚
          </p>
        </div>
        <input
          ref={fileRef}
          type="file"
          multiple
          accept={ACCEPT_ATTR}
          style={{ display: 'none' }}
          onChange={(e) => {
            void onFiles(Array.from(e.target.files ?? []))
            e.target.value = ''
          }}
        />
        <div className="dz-files">
          {jobs.map((job) => (
            <div className={`up ${job.phase === 'failed' ? 'fail' : ''}${job.stage === 'cancelled' ? ' cancelled' : ''}`} key={job.jobId}>
              <span className="nm" title={job.filename}>{job.filename}</span>
              <span className="stage">{jobStageText(job)}</span>
              <span className="track">
                <i className={job.phase === 'failed' ? 'o' : ''} style={{ width: `${job.progress}%` }} />
              </span>
              <span className="pc">
                {job.stage === 'cancelled' ? '已取消' : job.phase === 'done' ? '完成' : job.phase === 'failed' ? '失败' : `${job.progress}%`}
              </span>
              {job.phase === 'failed' && job.stage !== 'cancelled' && (
                <button className="up-retry" onClick={() => void retryJob(job)}>
                  重试
                </button>
              )}
              {job.phase === 'running' && (
                <button className="job-cancel" onClick={() => void onCancelJob(job)}>
                  取消
                </button>
              )}
              {job.error && job.phase === 'failed' && (
                <span className="ocr-card-hint warn" style={{ flexBasis: '100%' }}>{job.error}</span>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="toolbar">
        <div className="seg">
          {SEGS.map((s, i) => (
            <button
              key={s.label}
              className={seg === i ? 'on' : ''}
              onClick={() => {
                setSeg(i)
                gotoPage(1)
              }}
            >
              {s.label}
            </button>
          ))}
        </div>
        <div className="search">
          <Search size={15} />
          <input
            placeholder="搜索文档名或章节"
            value={keyword}
            onChange={(e) => {
              setKeyword(e.target.value)
              gotoPage(1)
            }}
          />
        </div>
        <div className="right">
          <button
            className="chip-filter"
            title="前往跨文档对比"
            onClick={() => navigate('/compare')}
          >
            <Columns2 size={13} />
            对比 {compareDocIds.length}/{MAX_COMPARE_DOCS}
          </button>
          <button
            className={`chip-filter${order === 'asc' ? ' sort-on' : ''}`}
            title="按上传时间排序"
            onClick={() => {
              setOrder((o) => (o === 'desc' ? 'asc' : 'desc'))
              gotoPage(1)
            }}
          >
            <Filter size={13} />
            上传时间 {order === 'desc' ? '↓' : '↑'}
          </button>
          <div className="view-toggle" title="切换网格 / 列表视图">
            <button
              className={view === 'list' ? 'on' : ''}
              title="列表视图"
              aria-pressed={view === 'list'}
              onClick={() => {
                setView('list')
                void putPrefs('list')
              }}
            >
              <List size={15} />
            </button>
            <button
              className={view === 'grid' ? 'on' : ''}
              title="网格视图"
              aria-pressed={view === 'grid'}
              onClick={() => {
                setView('grid')
                void putPrefs('grid')
              }}
            >
              <Grid3x3 size={15} />
            </button>
          </div>
        </div>
      </div>

      <div className="lib">
        <div className={view === 'grid' ? 'doc-grid' : 'doc-list'}>
          {isError && <div className="sp-empty">文档列表加载失败，稍后重试。</div>}
          {!isError && isLoading && <div className="sp-empty">正在加载文档…</div>}
          {!isError && !isLoading && docs.length === 0 && (
            <div className="empty-state lib-empty">
              <div className="empty-title">
                {total > 0
                  ? '当前页暂无数据'
                  : hasFilters
                    ? '未找到匹配文档'
                    : '文档库暂无文档'}
              </div>
              <div className="empty-hint">
                {total > 0
                  ? '该页暂时没有内容，可翻到其他页查看。'
                  : hasFilters
                    ? '换个关键词，或调整上方筛选条件试试。'
                    : '先上传文档，解析完成后会出现在这里。'}
              </div>
              {total === 0 && hasFilters && (
                <button className="btn sm" onClick={clearFilters}>
                  清空筛选
                </button>
              )}
            </div>
          )}
          {docs.map((doc) => {
            const pill = docPill(doc)
            const ocr: OcrDocStatus | undefined = ocrMap[doc.doc_id]
            const cardOcr = isOcrBranch(doc.status)
            const cardFlight = isInFlight(doc)
            const ocrState = ocrButtonState({
              status: doc.status,
              hasCache: ocr?.has_cache ?? false,
              cloudAvailable,
              cloudReason,
            })
            const compared = compareDocIds.includes(doc.doc_id)
            const renaming = renameId === doc.doc_id
            return (
              <div
                key={doc.doc_id}
                data-doc-id={doc.doc_id}
                data-doc-name={doc.doc_name}
                className={`doc-card ${selectedDocId === doc.doc_id ? 'on' : ''}${compared ? ' compared' : ''}${
                  flashDocId === doc.doc_id ? ' flash' : ''
                }`}
                onClick={() => selectDoc(doc.doc_id)}
              >
                <div className={`doc-ico ${doc.file_type === 'docx' ? 'word' : ''}`}>
                  <File size={14} />
                  <span>{doc.file_type.toUpperCase()}</span>
                </div>
                <div className="doc-main">
                  {renaming ? (
                    <div>
                      <input
                        className="rename-input"
                        value={renameDraft}
                        autoFocus
                        onChange={(e) => setRenameDraft(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') void submitRename(doc)
                          if (e.key === 'Escape') setRenameId(null)
                        }}
                        onClick={(e) => e.stopPropagation()}
                      />
                      {renameError && <div className="rename-error">{renameError}</div>}
                    </div>
                  ) : (
                    <div
                      className="doc-title rename-target"
                      role="button"
                      tabIndex={0}
                      title={doc.doc_name}
                      aria-label={`双击改名：${doc.doc_name}（Enter 保存 / Esc 取消）`}
                      onDoubleClick={(e) => {
                        e.stopPropagation()
                        startRename(doc)
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === 'F2') {
                          e.preventDefault()
                          startRename(doc)
                        }
                      }}
                    >
                      {doc.doc_name}
                    </div>
                  )}
                  <div className="doc-sub">
                    <span>{doc.pages != null ? `${doc.pages} 页` : '页数 —'}</span>
                    <i className="sep" />
                    <span>{doc.words ? `${(doc.words / 10000).toFixed(1)} 万字` : '字数 —'}</span>
                    <i className="sep" />
                    <span>
                      {doc.status === 'ocr_running'
                        ? 'OCR 中'
                        : cardOcr
                          ? '待 OCR'
                          : cardFlight
                            ? '识别中'
                            : `${doc.chapters} 章`}
                    </span>
                    <i className="sep" />
                    <span>{cardOcr || cardFlight ? '片段 —' : `${doc.chunks.toLocaleString('en-US')} 片段`}</span>
                    <i className="sep" />
                    <span>{formatRelativeTime(doc.uploaded_at)}</span>
                  </div>
                  <div className="doc-tags">
                    <span className={`pill ${pill.cls}`}>
                      {doc.status === 'parsing' && <i className="live" />}
                      {pill.text}
                    </span>
                    {doc.category && (
                      <span className="cat-pill">
                        <select
                          value={doc.category}
                          title="修改分类"
                          onClick={(e) => e.stopPropagation()}
                          onChange={(e) =>
                            void onChangeCategory(doc, (e.target.value || null) as DocCategory | null)
                          }
                        >
                          <option value="primary">{CATEGORY_LABEL.primary}</option>
                          <option value="compare">{CATEGORY_LABEL.compare}</option>
                          <option value="reference">{CATEGORY_LABEL.reference}</option>
                        </select>
                      </span>
                    )}
                    {!doc.category && (
                      <span className="cat-pill" title="设置分类">
                        <select
                          value=""
                          onClick={(e) => e.stopPropagation()}
                          onChange={(e) =>
                            e.target.value && void onChangeCategory(doc, e.target.value as DocCategory)
                          }
                        >
                          <option value="">分类</option>
                          <option value="primary">{CATEGORY_LABEL.primary}</option>
                          <option value="compare">{CATEGORY_LABEL.compare}</option>
                          <option value="reference">{CATEGORY_LABEL.reference}</option>
                        </select>
                      </span>
                    )}
                    {ocr?.has_cache && <span className="ocr-cache-tag">离线缓存</span>}
                  </div>
                  {ocrState.action !== 'none' && ocrState.hint && (
                    <div className={`ocr-card-hint${ocrState.disabled ? ' warn' : ''}`}>{ocrState.hint}</div>
                  )}
                </div>
                <div className="doc-act" onClick={(e) => e.stopPropagation()}>
                  <button
                    className="icon-btn"
                    title="章节总结"
                    onClick={() => {
                      selectDoc(doc.doc_id)
                      panelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
                    }}
                  >
                    <FileText size={15} />
                  </button>
                  <button
                    className="icon-btn"
                    title={compared ? '移出对比' : '加入对比'}
                    onClick={() => onCompare(doc)}
                  >
                    <Columns2 size={15} />
                  </button>
                  {ocrState.action === 'none' && (
                    <button className="icon-btn" title="导出文档" onClick={() => void onExportDocument()}>
                      <Download size={15} />
                    </button>
                  )}
                  {ocrState.action === 'none' && (
                    <button
                      className="icon-btn"
                      title="重新解析"
                      disabled={cardFlight || reparseMutation.isPending}
                      onClick={() => void onReparse(doc)}
                    >
                      <RefreshCw size={15} />
                    </button>
                  )}
                  {ocrState.action !== 'none' && (
                    <button
                      className={`ocr-btn ocr-${ocrState.action}${ocrState.disabled ? ' disabled' : ''}`}
                      disabled={ocrState.disabled}
                      title={ocrState.hint}
                      onClick={() => void onTriggerOcr(doc)}
                    >
                      {ocrState.label}
                    </button>
                  )}
                  <ConfirmButton
                    className="icon-btn del"
                    label={<Trash2 size={15} />}
                    title="删除"
                    confirmLabel="确认删除"
                    onConfirm={() => onDelete(doc)}
                  />
                </div>
              </div>
            )
          })}

          {!isError && !isLoading && total > 0 && (
            <nav className="pager" role="navigation" aria-label="文档分页">
              <span className="pager-count">共 {total} 篇</span>
              <span className="pager-spacer" />
              <button
                type="button"
                aria-label="上一页"
                disabled={page <= 1}
                onClick={() => gotoPage(Math.max(1, page - 1))}
              >
                上一页
              </button>
              <span
                className="pager-page"
                role="status"
                aria-live="polite"
                aria-label={`第 ${page} 页，共 ${totalPages} 页`}
              >
                {page} / {totalPages}
              </span>
              <button
                type="button"
                aria-label="下一页"
                disabled={page >= totalPages}
                onClick={() => gotoPage(Math.min(totalPages, page + 1))}
              >
                下一页
              </button>
              <span className="pager-hint">页码已记在地址栏，刷新不变</span>
            </nav>
          )}
        </div>

        <div className="panel" ref={panelRef}>
          <div className="panel-head">
            <BookOpen size={15} style={{ color: 'var(--jade)' }} />
            <div className="t">章节结构</div>
            <span className="pill jade">{chapterBadge} 章</span>
          </div>
          <div className="panel-body">
            <div
              style={{
                fontSize: 11.5,
                color: 'var(--ink-3)',
                lineHeight: 1.6,
                marginBottom: 10,
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {selected?.doc_name ?? '选择左侧文档查看章节'}
            </div>
            <div className="chap-tools">
              <button className="btn sm" disabled={!selected || genScope === 'document'} onClick={() => void generateDocumentSummary()}>
                <Sparkles size={15} />
                {genScope === 'document' ? '总结中…' : '生成全文总结'}
              </button>
              <button className="btn sm ghost" title="导出文档" disabled={!selected} onClick={() => void onExportDocument()}>
                <Download size={15} />
              </button>
            </div>

            {genScope === 'document' && chapterProgress && (
              <div className="sum-progress">
                <span>第 {chapterProgress.index}/{chapterProgress.total} 章</span>
                <span className="track">
                  <i style={{ width: `${(chapterProgress.index / Math.max(1, chapterProgress.total)) * 100}%` }} />
                </span>
                <span className="pc">{chapterProgress.title ?? ''}</span>
              </div>
            )}

            {documentSummary && (
              <div className="sum-card">
                <div className="lbl">全文摘要</div>
                <SummaryText text={documentSummary.summary} lineClamp={4} />
              </div>
            )}

            {selected?.status === 'needs_ocr' ? (
              <div className="chap ocr-note">
                <span className="nm">
                  {selectedOcr?.has_cache
                    ? '该文档已有离线解析缓存，可直接问答；点击卡片「离线缓存解析」补全章节结构。'
                    : '该文档为纯图扫描件，尚未完成 OCR，暂无可检索章节；点击卡片「开始解析」触发 OCR。'}
                </span>
              </div>
            ) : selected?.status === 'ocr_running' ? (
              <div className="chap ocr-note">
                <span className="nm">OCR 任务进行中，进度实时推送，完成后章节结构会出现在这里。</span>
              </div>
            ) : selected?.status === 'ocr_failed' ? (
              <div className="chap ocr-note">
                <span className="nm">
                  OCR 未完成
                  {selectedOcr?.error ? `：${selectedOcr.error}` : ''}，可点击卡片「重试」再次触发。
                </span>
              </div>
            ) : inFlight ? (
              <div className="chap ocr-note">
                <span className="nm">文档正在解析中，章节结构待解析完成后展示。</span>
              </div>
            ) : (
              <>
                {flatChapters.length === 0 && (
                  <div className="chap ocr-note">
                    <span className="nm">暂无章节数据，等待解析完成。</span>
                  </div>
                )}
                {flatChapters.map(({ node, depth, expanded, childCount }, i) => (
                  <div
                    key={chapterId(node)}
                    className={`chap tree ${activeChapterId === chapterId(node) ? 'on' : ''}`}
                    style={{ paddingLeft: 8 + depth * 16 }}
                  >
                    {childCount > 0 ? (
                      <button
                        className="tree-caret"
                        title={expanded ? '折叠' : '展开'}
                        onClick={(e) => {
                          e.stopPropagation()
                          toggleChapter(chapterId(node))
                        }}
                      >
                        <ChevronDown size={13} className={expanded ? '' : 'closed'} />
                      </button>
                    ) : (
                      <span className="tree-spacer" />
                    )}
                    <span className="no">{String(i + 1).padStart(2, '0')}</span>
                    <span className="nm" onClick={() => openChapter(node)}>
                      {node.title}
                      {node.has_summary && <span className="chap-sum-dot" title="已有章节摘要" />}
                    </span>
                    <span className="pg">{chapterPageLabel(node.page_start, node.page_end)}</span>
                  </div>
                ))}
              </>
            )}

            <div className="sum-card">
              <div className="lbl">本章一句话摘要</div>
              <SummaryText
                text={chapterSummaryText}
                placeholder={
                  chapterGenerateDisabled.disabled
                    ? chapterGenerateDisabled.reason
                    : '本章摘要尚未生成，点击下方按钮由模型按目录提炼。'
                }
              />
              <div className="sum-foot">
                <button
                  className="btn sm"
                  disabled={!chapterSummaryText || copied}
                  onClick={() => void onCopyChapter()}
                >
                  <Copy size={15} />
                  {copied ? '已复制' : '复制'}
                </button>
                <button
                  className="btn sm"
                  disabled={!chapterSummaryText}
                  onClick={() => void onExportChapter()}
                >
                  <Download size={15} />
                  导出本章
                </button>
                <button
                  className="btn sm ghost"
                  disabled={chapterGenerateDisabled.disabled || genScope === 'chapter'}
                  title={chapterGenerateDisabled.reason}
                  onClick={() => void generateChapterSummary()}
                >
                  <Sparkles size={15} />
                  {chapterSummaryLoading ? '生成中…' : '生成本章摘要'}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
