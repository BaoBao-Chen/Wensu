import { useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import * as Checkbox from '@radix-ui/react-checkbox'
import { Check, Download, FileJson, FileText, ShieldCheck, X } from 'lucide-react'
import { useUiStore } from '@/store/uiStore'

type Format = 'json' | 'md' | 'pdf'
type Scope = 'current' | 'selected' | 'all'

const FORMATS: Array<{
  id: Format
  title: string
  desc: string
  icon: React.ReactNode
}> = [
  { id: 'json', title: 'JSON 数据包', desc: '兼容 DeepSeek v3 结构，含完整思考链', icon: <FileJson size={16} /> },
  { id: 'md', title: 'Markdown', desc: '带引用锚点的 .md，适合放进论文附录', icon: <FileText size={16} /> },
  { id: 'pdf', title: 'PDF 报告', desc: '含原文截图与页码，可直接打印存档', icon: <Download size={16} /> },
]

const SCOPES: Array<{ id: Scope; label: string; hint: string }> = [
  { id: 'current', label: '当前会话 · 第三章架构与用例一致性核查', hint: '12 条消息' },
  { id: 'selected', label: '已勾选的 2 条会话', hint: '18 条消息' },
  { id: 'all', label: '全部 24 条会话', hint: '约 4.2 MB' },
]

const INCLUDE_ITEMS: Array<{ key: 'citations' | 'retrieval' | 'verification' | 'metadata'; label: string; hint?: string }> = [
  { key: 'retrieval', label: '思考与检索过程' },
  { key: 'citations', label: '引用原文片段与页码', hint: '推荐' },
  { key: 'verification', label: '关联文档清单' },
  { key: 'metadata', label: 'token 用量与耗时统计' },
]

export function ExportDialog() {
  const open = useUiStore((s) => s.exportOpen)
  const setOpen = useUiStore((s) => s.setExportOpen)
  const [format, setFormat] = useState<Format>('json')
  const [scope, setScope] = useState<Scope>('current')
  const [include, setInclude] = useState({ retrieval: true, citations: true, verification: true, metadata: false })

  const toggleInclude = (key: keyof typeof include) =>
    setInclude((prev) => ({ ...prev, [key]: !prev[key] }))

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Portal>
        <Dialog.Overlay className="modal-overlay" />
        <Dialog.Content className="modal" aria-describedby={undefined}>
          <div className="m-head">
            <div>
              <Dialog.Title asChild>
                <h3>导出问答记录</h3>
              </Dialog.Title>
              <p>导出的 JSON 数据包与 DeepSeek 网页版导出结构一致，可直接导入或用于归档。</p>
            </div>
            <Dialog.Close className="icon-btn" style={{ marginLeft: 'auto' }} title="关闭">
              <X size={18} />
            </Dialog.Close>
          </div>

          <div className="m-body">
            <div>
              <div className="f-label">导出格式</div>
              <div className="fmt-grid">
                {FORMATS.map((f) => (
                  <button
                    key={f.id}
                    className={`fmt ${format === f.id ? 'on' : ''}`}
                    onClick={() => setFormat(f.id)}
                  >
                    <div className="fi2">{f.icon}</div>
                    <b>{f.title}</b>
                    <span>{f.desc}</span>
                  </button>
                ))}
              </div>

              <div className="f-label">导出范围</div>
              <div className="opt-list">
                {SCOPES.map((opt) => (
                  <div
                    key={opt.id}
                    className={`opt ${scope === opt.id ? 'on' : ''}`}
                    onClick={() => setScope(opt.id)}
                  >
                    <Checkbox.Root
                      className="cbx"
                      checked={scope === opt.id}
                      onCheckedChange={() => setScope(opt.id)}
                    >
                      <Checkbox.Indicator>
                        <Check size={10} />
                      </Checkbox.Indicator>
                    </Checkbox.Root>
                    {opt.label}
                    <span className="hint">{opt.hint}</span>
                  </div>
                ))}
              </div>

              <div className="f-label">包含内容</div>
              <div className="opt-list">
                {INCLUDE_ITEMS.map((item) => (
                  <div
                    key={item.key}
                    className={`opt ${include[item.key] ? 'on' : ''}`}
                    onClick={() => toggleInclude(item.key)}
                  >
                    <Checkbox.Root
                      className="cbx"
                      checked={include[item.key]}
                      onCheckedChange={() => toggleInclude(item.key)}
                    >
                      <Checkbox.Indicator>
                        <Check size={10} />
                      </Checkbox.Indicator>
                    </Checkbox.Root>
                    {item.label}
                    {item.hint && <span className="hint">{item.hint}</span>}
                  </div>
                ))}
              </div>
            </div>

            <div className="m-preview">
              <div className="ph">导出目录预览</div>
              <div className="tree">
                <div className="d">wensu_export_2026-12-25/</div>
                <div>
                  ├─ <span className="idx">manifest.json</span> <span className="c">{'{v:3}'}</span>
                </div>
                <div>
                  ├─ <span className="idx">user.json</span>
                </div>
                <div>
                  ├─ <span className="idx">chat_session_index.json</span>
                </div>
                <div>
                  └─ <span className="d">chat_sessions/</span>
                </div>
                <div>
                  &nbsp;&nbsp;&nbsp;├─ <span className="f">1e1c82d5….json</span>
                </div>
                <div>
                  &nbsp;&nbsp;&nbsp;│&nbsp;&nbsp;<span className="c">12 条 · 思考链</span>
                </div>
                <div>
                  &nbsp;&nbsp;&nbsp;│&nbsp;&nbsp;<span className="c">4 处引用</span>
                </div>
                <div>
                  &nbsp;&nbsp;&nbsp;└─ <span className="f">60353fec….json</span>
                </div>
                <div>
                  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<span className="c">2 条 · 无引用</span>
                </div>
              </div>
              <div style={{ borderTop: '1px solid rgba(255,255,255,.12)', margin: '12px 0 10px' }} />
              <div style={{ fontSize: '10.5px', color: 'rgba(220,232,230,.55)', lineHeight: 1.8 }}>
                文件名：<span style={{ color: '#EAD9AE', fontFamily: 'var(--mono)', fontSize: '10px' }}>wensu_export_2026-12-25.zip</span>
                <br />
                预计大小 4.2 MB · 24 条会话
              </div>
            </div>
          </div>

          <div className="m-foot">
            <div className="note">
              <ShieldCheck size={14} />
              导出内容仅包含你上传的文档与问答，不含其他用户数据
            </div>
            <Dialog.Close className="btn">取消</Dialog.Close>
            <button className="btn primary" onClick={() => setOpen(false)}>
              <Download size={16} />
              导出
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
