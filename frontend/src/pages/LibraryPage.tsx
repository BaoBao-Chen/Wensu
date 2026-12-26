import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  BookOpen,
  ChevronDown,
  Columns2,
  Download,
  File,
  FileText,
  Filter,
  Grid3x3,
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
  useOcrCloud,
  useOcrStatus,
  useReparseDocument,
  useStats,
  useTriggerOcr,
} from '@/api/queries'
import { streamOcrJob } from '@/api/ocr'
import { API_BASE } from '@/api/http'
import { useUiStore } from '@/store/uiStore'
import type { ChapterNode, DocumentSummary, DocStatus, OcrDocStatus } from '@/api/types'
import { formatRelativeTime } from '@/lib/utils'
import { flattenTree, findChapter, chapterId } from '@/lib/chapters'
import {
  createJobState,
  reduceJobEvent,
  resetForRetry,
  stageLabel,
  type JobState,
} from '@/lib/uploadJob'
import { isOcrBranch, ocrButtonState } from '@/lib/ocr'
import {
  armDelete,
  canConfirmDelete,
  clearDelete,
  DELETE_ARM_TTL,
  type DeleteArm,
} from '@/lib/docActions'
import '@/styles/ocr-card.css'

const SEGS: { label: string; status: DocStatus | undefined }[] = [
  { label: '全部', status: undefined },
  { label: '已解析', status: 'indexed' },
  { label: '待 OCR', status: 'needs_ocr' },
  { label: '解析中', status: 'parsing' },
  { label: '失败', status: 'failed' },
]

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

/** 解析进行中（非终态） */
function isInFlight(doc: DocumentSummary | undefined): boolean {
  if (!doc) return false
  return IN_FLIGHT.includes(doc.status)
}

export function LibraryPage() {
  const queryClient = useQueryClient()
  const [seg, setSeg] = useState(0)
  const [keyword, setKeyword] = useState('')
  const selectedDocId = useUiStore((s) => s.selectedDocId)
  const selectDoc = useUiStore((s) => s.selectDoc)

  const { data: docs, isLoading, isError } = useDocuments({
    query: keyword || undefined,
    status: SEGS[seg].status,
    pageSize: 100,
  })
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

  const [jobs, setJobs] = useState<JobState[]>([])
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null)
  const [arm, setArm] = useState<DeleteArm>(clearDelete())
  const fileRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<Map<string, { abort: () => void }>>(new Map())

  const selected = docs?.find((d) => d.doc_id === selectedDocId)
  const selectedOcr = selected ? ocrMap[selected.doc_id] : undefined
  const inFlight = isInFlight(selected)

  // 当前选中项不在列表中时，默认选中第一篇（优先已解析）
  useEffect(() => {
    if (!docs || docs.length === 0 || selected) return
    const firstIndexed = docs.find((d) => d.status === 'indexed') ?? docs[0]
    selectDoc(firstIndexed.doc_id)
  }, [docs, selected, selectDoc])

  // 卸载时中断未结束的任务流
  useEffect(() => {
    const aborts = abortRef.current
    return () => {
      aborts.forEach((client) => client.abort())
      aborts.clear()
    }
  }, [])

  const attachJobStream = (jobId: string) => {
    const client = streamDocumentJob(jobId, {
      onEvent: (frame) => {
        setJobs((prev) => prev.map((j) => (j.jobId === jobId ? reduceJobEvent(j, frame) : j)))
        if (frame.event === 'done' || frame.event === 'error') {
          void queryClient.invalidateQueries({ queryKey: ['documents'] })
        }
      },
      onError: (err) =>
        setJobs((prev) =>
          prev.map((j) =>
            j.jobId === jobId
              ? { ...j, phase: 'failed', error: err instanceof Error ? err.message : '任务读取失败' }
              : j,
          ),
        ),
    })
    abortRef.current.set(jobId, client)
  }

  const attachOcrJobStream = (jobId: string) => {
    let stageRefreshed = false
    const client = streamOcrJob(jobId, {
      onEvent: (frame) => {
        setJobs((prev) => prev.map((j) => (j.jobId === jobId ? reduceJobEvent(j, frame) : j)))
        // 首帧 stage 后刷新一次文档列表，使卡片由「开始解析」翻为「解析中」（SSE 驱动，非轮询）
        if (!stageRefreshed && frame.event === 'stage') {
          stageRefreshed = true
          void queryClient.invalidateQueries({ queryKey: ['documents'] })
        }
        if (frame.event === 'done' || frame.event === 'error') {
          void queryClient.invalidateQueries({ queryKey: ['documents'] })
          void queryClient.invalidateQueries({ queryKey: ['documents', 'ocr-status'] })
        }
      },
      onError: (err) =>
        setJobs((prev) =>
          prev.map((j) =>
            j.jobId === jobId
              ? { ...j, phase: 'failed', error: err instanceof Error ? err.message : 'OCR 任务读取失败' }
              : j,
          ),
        ),
    })
    abortRef.current.set(jobId, client)
  }

  const onTriggerOcr = async (doc: DocumentSummary) => {
    try {
      const h = await triggerOcrMutation.mutateAsync({ docId: doc.doc_id })
      setJobs((prev) => [...prev, createJobState(h.job_id, doc.doc_name, doc.doc_id)])
      attachOcrJobStream(h.job_id)
    } catch (err) {
      setJobs((prev) => [
        ...prev,
        {
          jobId: `ocr-${doc.doc_id}`,
          docId: doc.doc_id,
          filename: doc.doc_name,
          phase: 'failed' as const,
          stage: 'pending',
          progress: 0,
          message: null,
          error: err instanceof Error ? err.message : 'OCR 触发失败',
        },
      ])
    }
  }

  const onFiles = async (files: File[]) => {
    if (files.length === 0) return
    try {
      const handles = await uploadDocuments(files)
      handles.forEach((h, i) => {
        const filename = h.filename ?? files[i]?.name ?? '未命名文档'
        if (!h.job_id || h.status === 'failed') {
          setJobs((prev) => [
            ...prev,
            {
              jobId: h.job_id || `upload-${Date.now()}-${i}`,
              docId: h.doc_id,
              filename,
              phase: 'failed' as const,
              stage: 'pending',
              progress: 0,
              message: null,
              error: h.error ?? '上传受理失败',
            },
          ])
          return
        }
        setJobs((prev) => [...prev, createJobState(h.job_id, filename, h.doc_id)])
        attachJobStream(h.job_id)
      })
    } catch (err) {
      setJobs((prev) => [
        ...prev,
        {
          jobId: `upload-${Date.now()}`,
          docId: null,
          filename: files.map((f) => f.name).join('、'),
          phase: 'failed',
          stage: 'pending',
          progress: 0,
          message: null,
          error: err instanceof Error ? err.message : '上传失败',
        },
      ])
    }
  }

  const onReparse = async (doc: DocumentSummary) => {
    try {
      const h = await reparseMutation.mutateAsync({ docId: doc.doc_id })
      setJobs((prev) => [...prev, createJobState(h.job_id, doc.doc_name, doc.doc_id)])
      attachJobStream(h.job_id)
    } catch (err) {
      setJobs((prev) => [
        ...prev,
        {
          jobId: `reparse-${doc.doc_id}`,
          docId: doc.doc_id,
          filename: doc.doc_name,
          phase: 'failed',
          stage: 'pending',
          progress: 0,
          message: null,
          error: err instanceof Error ? err.message : '重新解析失败',
        },
      ])
    }
  }

  const onDelete = (doc: DocumentSummary) => {
    const now = Date.now()
    if (canConfirmDelete(arm, doc.doc_id, now)) {
      deleteMutation.mutate(
        { docId: doc.doc_id },
        { onSuccess: () => setArm(clearDelete()) },
      )
    } else {
      setArm(armDelete(doc.doc_id, now))
      window.setTimeout(() => {
        setArm((prev) => (canConfirmDelete(prev, doc.doc_id, Date.now()) ? clearDelete() : prev))
      }, DELETE_ARM_TTL)
    }
  }

  const retryJob = (job: JobState) => {
    setJobs((prev) => prev.map((j) => (j.jobId === job.jobId ? resetForRetry(j) : j)))
    attachJobStream(job.jobId)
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
    const page = node.page_start ?? node.page_end
    if (!selected?.doc_id) return
    const url = `${API_BASE}/documents/${encodeURIComponent(selected.doc_id)}/file${
      page != null ? `#page=${page}` : ''
    }`
    window.open(url, '_blank', 'noopener')
  }

  const flatChapters = flattenTree(chapters ?? [], collapsed)
  const activeChapter = activeChapterId ? findChapter(chapters ?? [], activeChapterId) : null
  const indexedCount = docs?.filter((d) => d.status === 'indexed').length ?? 0
  const chapterBadge = selected?.chapters ?? chapters?.length ?? 0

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
          <button className="btn">
            <RefreshCw size={16} />
            重建索引
          </button>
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
            {indexedCount}
            {docs?.length != null ? ` / ${docs.length}` : ''}
          </b>
          <span>已完成解析</span>
          <i className="bar" style={{ width: '75%' }} />
        </div>
      </div>

      <div className="dropzone">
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
            单文件 ≤ 80 MB，支持批量 · 自动识别<b>目录、图表、公式</b>与页眉页脚
          </p>
        </div>
        <input
          ref={fileRef}
          type="file"
          multiple
          accept=".pdf,.docx"
          style={{ display: 'none' }}
          onChange={(e) => {
            void onFiles(Array.from(e.target.files ?? []))
            e.target.value = ''
          }}
        />
        <div className="dz-files">
          {jobs.map((job) => (
            <div className={`up ${job.phase === 'failed' ? 'fail' : ''}`} key={job.jobId}>
              <span className="nm" title={job.filename}>{job.filename}</span>
              <span className="stage">{stageLabel(job.stage)}</span>
              <span className="track">
                <i className={job.phase === 'failed' ? 'o' : ''} style={{ width: `${job.progress}%` }} />
              </span>
              <span className="pc">
                {job.phase === 'done' ? '完成' : job.phase === 'failed' ? '失败' : `${job.progress}%`}
              </span>
              {job.phase === 'failed' && (
                <button className="up-retry" onClick={() => retryJob(job)}>
                  重试
                </button>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="toolbar">
        <div className="seg">
          {SEGS.map((s, i) => (
            <button key={s.label} className={seg === i ? 'on' : ''} onClick={() => setSeg(i)}>
              {s.label}
            </button>
          ))}
        </div>
        <div className="search">
          <Search size={15} />
          <input
            placeholder="搜索文档名或章节"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        <div className="right">
          <button className="chip-filter on">
            <Filter size={13} />
            按上传时间
          </button>
          <button className="icon-btn" style={{ border: '1px solid var(--line)', background: '#fff' }}>
            <Grid3x3 size={15} />
          </button>
        </div>
      </div>

      <div className="lib">
        <div className="doc-list">
          {isError && <div className="sp-empty">文档列表加载失败，稍后重试。</div>}
          {!isError && isLoading && <div className="sp-empty">正在加载文档…</div>}
          {!isError && !isLoading && docs?.length === 0 && (
            <div className="sp-empty">没有匹配「{keyword}」的文档。</div>
          )}
          {docs?.map((doc) => {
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
            const armed = canConfirmDelete(arm, doc.doc_id, Date.now())
            return (
              <div
                key={doc.doc_id}
                className={`doc-card ${selectedDocId === doc.doc_id ? 'on' : ''}`}
                onClick={() => selectDoc(doc.doc_id)}
              >
                <div className={`doc-ico ${doc.file_type === 'docx' ? 'word' : ''}`}>
                  <File size={14} />
                  <span>{doc.file_type.toUpperCase()}</span>
                </div>
                <div className="doc-main">
                  <div className="doc-title">{doc.doc_name}</div>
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
                    {ocr?.has_cache && <span className="ocr-cache-tag">离线缓存</span>}
                  </div>
                  {ocrState.action !== 'none' && ocrState.hint && (
                    <div className={`ocr-card-hint${ocrState.disabled ? ' warn' : ''}`}>{ocrState.hint}</div>
                  )}
                </div>
                <div className="doc-act" onClick={(e) => e.stopPropagation()}>
                  {ocrState.action !== 'none' ? (
                    <button
                      className={`ocr-btn ocr-${ocrState.action}${ocrState.disabled ? ' disabled' : ''}`}
                      disabled={ocrState.disabled}
                      title={ocrState.hint}
                      onClick={() => void onTriggerOcr(doc)}
                    >
                      {ocrState.label}
                    </button>
                  ) : (
                    <>
                      <button
                        className="icon-btn"
                        title="重新解析"
                        disabled={cardFlight || reparseMutation.isPending}
                        onClick={() => void onReparse(doc)}
                      >
                        <RefreshCw size={15} />
                      </button>
                      <button className="icon-btn" title="加入对比" onClick={() => selectDoc(doc.doc_id)}>
                        <Columns2 size={15} />
                      </button>
                      <button className="icon-btn" title="导出">
                        <Download size={15} />
                      </button>
                    </>
                  )}
                  <button
                    className={`icon-btn del ${armed ? 'armed' : ''}`}
                    title={armed ? '再次点击确认删除' : '删除'}
                    onClick={() => onDelete(doc)}
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              </div>
            )
          })}
        </div>

        <div className="panel">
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
              <button className="btn sm">
                <Sparkles size={15} />
                生成全文总结
              </button>
              <button className="btn sm ghost">
                <Download size={15} />
              </button>
            </div>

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
                    <span className="nm" onClick={() => openChapter(node)}>{node.title}</span>
                    <span className="pg">p.{node.page_start ?? '—'}</span>
                  </div>
                ))}
              </>
            )}

            <div className="sum-card">
              <div className="lbl">本章一句话摘要</div>
              <p>
                {activeChapter?.summary ?? '本章摘要尚未生成，点击「生成全文总结」由模型按目录逐章提炼。'}
              </p>
              <div className="sum-foot">
                <button className="btn sm">
                  <FileText size={15} />
                  复制
                </button>
                <button className="btn sm">
                  <Download size={15} />
                  导出本章
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
