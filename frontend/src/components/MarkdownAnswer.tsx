import { memo, Children, cloneElement, isValidElement, type ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { safeHref } from '@/lib/chatPlanFixes'

/**
 * 答案渲染：react-markdown + remark-gfm。
 * 正文中的 ⟦n⟧ 占位符抽取为可点击橙色角标，点击回调到右栏定位高亮。
 * 不使用 dangerouslySetInnerHTML。
 */

interface MarkdownAnswerProps {
  content: string
  activeCite: number | null
  onCite: (n: number) => void
  /** 流式进行中：末尾渲染闪烁光标；未闭合的 Markdown 按段落先渲染 */
  live?: boolean
}

/** 角标标记兼容三种写法：⟦n⟧ / [来源 n] / [n]（契约 §3.3） */
const CITE_RE = /⟦(\d+)⟧|\[来源\s*(\d+)\]|\[(\d+)\]/g

function splitCites(text: string, activeCite: number | null, onCite: (n: number) => void): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  let k = 0
  let m: RegExpExecArray | null
  CITE_RE.lastIndex = 0
  while ((m = CITE_RE.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const n = Number(m[1] ?? m[2] ?? m[3])
    out.push(
      <button
        key={k++}
        className={`cite ${activeCite === n ? 'on' : ''}`}
        onClick={() => onCite(n)}
      >
        {n}
      </button>,
    )
    last = CITE_RE.lastIndex
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

function walk(children: ReactNode, activeCite: number | null, onCite: (n: number) => void): ReactNode {
  return Children.map(children, (child, idx) => {
    if (typeof child === 'string') return splitCites(child, activeCite, onCite)
    if (isValidElement(child)) {
      const props = child.props as { children?: ReactNode }
      return cloneElement(child, { key: idx }, walk(props.children, activeCite, onCite))
    }
    return child
  })
}

function Cell({ children, pill }: { children?: ReactNode; pill?: 'conflict' | 'agree' }) {
  const text = typeof children === 'string' ? children.trim() : ''
  if (pill === 'conflict' || text === '冲突') {
    return (
      <td>
        <span className="pill orange">冲突</span>
      </td>
    )
  }
  if (pill === 'agree' || text === '一致') {
    return (
      <td>
        <span className="pill jade">一致</span>
      </td>
    )
  }
  return <td>{children}</td>
}

function MarkdownAnswer({ content, activeCite, onCite, live }: MarkdownAnswerProps) {
  const components = {
    p: ({ children }: { children?: ReactNode }) => <p>{walk(children, activeCite, onCite)}</p>,
    li: ({ children }: { children?: ReactNode }) => <li>{walk(children, activeCite, onCite)}</li>,
    strong: ({ children }: { children?: ReactNode }) => (
      <strong>{walk(children, activeCite, onCite)}</strong>
    ),
    em: ({ children }: { children?: ReactNode }) => <em>{walk(children, activeCite, onCite)}</em>,
    h3: ({ children }: { children?: ReactNode }) => <h3>{walk(children, activeCite, onCite)}</h3>,
    h2: ({ children }: { children?: ReactNode }) => <h2>{walk(children, activeCite, onCite)}</h2>,
    h4: ({ children }: { children?: ReactNode }) => <h4>{walk(children, activeCite, onCite)}</h4>,
    table: ({ children }: { children?: ReactNode }) => <table className="tbl">{children}</table>,
    th: ({ children }: { children?: ReactNode }) => <th>{walk(children, activeCite, onCite)}</th>,
    td: ({ children }: { children?: ReactNode }) => <Cell>{children}</Cell>,
    // M-039：链接协议白名单；危险协议（javascript:/data:/vbscript: 等）渲染为纯文本 span，
    // 不挂可执行 href；全程不使用 dangerouslySetInnerHTML。
    a: ({ href, children }: { href?: string; children?: ReactNode }) => {
      const safe = safeHref(href)
      if (!safe) return <span>{children}</span>
      return (
        <a href={safe} target="_blank" rel="noopener noreferrer">
          {children}
        </a>
      )
    },
  }

  return (
    <div className="answer">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {content}
      </ReactMarkdown>
      {live && <span className="stream-caret" aria-hidden="true" />}
    </div>
  )
}

export default memo(MarkdownAnswer)
