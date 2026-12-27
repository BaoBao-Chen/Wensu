/**
 * 对比结果展示纯函数：短文档名、对齐度语义解释、富文本分段（《文档》/ [来源 N]）。
 * 仅做展示层变换，不改变后端数据。
 */

/** 去掉常见文档扩展名，得到用于内联展示的短名（保留标题与作者）。 */
export function shortDocName(name: string): string {
  if (!name) return ''
  return name.replace(/\.(pdf|docx|doc|md|markdown|txt|html|htm|xhtml|pptx|ppt|xlsx|xls)$/i, '').trim()
}

export type AlignTone = 'low' | 'mid' | 'high' | 'none'

export interface AlignInterpretation {
  tone: AlignTone
  label: string
  desc: string
}

/** 把 0~1 的对齐度映射为学生可理解的语义标签与解释。 */
export function alignInterpretation(value: number | null | undefined): AlignInterpretation {
  if (value == null || Number.isNaN(value)) {
    return { tone: 'none', label: '暂无对齐度', desc: '本轮未计算对齐度。' }
  }
  const pct = Math.round(value * 100)
  if (pct < 40) {
    return {
      tone: 'low',
      label: '差异较大 · 互补为主',
      desc: '两篇在方法/指标/结论上重合较少，更适合做互补对照，而非直接互证。',
    }
  }
  if (pct < 70) {
    return {
      tone: 'mid',
      label: '部分对齐 · 可交叉借鉴',
      desc: '部分维度可对照借鉴，引用时注意口径差异。',
    }
  }
  return {
    tone: 'high',
    label: '高度一致 · 可互证',
    desc: '多数维度高度一致，可作为相互印证的依据。',
  }
}

export type RichSegment =
  | { type: 'text'; value: string }
  | { type: 'doc'; full: string; short: string }
  | { type: 'src'; value: string }

/** 把含 《文档名》 与 [来源 N] 的文本拆成可渲染片段，便于分层/缩短展示。 */
export function splitRichText(text: string): RichSegment[] {
  if (!text) return []
  const re = /《([^》]+)》|\[来源\s*(\d+)\]/g
  const out: RichSegment[] = []
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push({ type: 'text', value: text.slice(last, m.index) })
    if (m[1] != null) {
      out.push({ type: 'doc', full: m[1], short: shortDocName(m[1]) })
    } else {
      out.push({ type: 'src', value: m[2] })
    }
    last = m.index + m[0].length
  }
  if (last < text.length) out.push({ type: 'text', value: text.slice(last) })
  return out
}

/** 把结论文本按句号/分号/换行切成意群段落，避免一大段不分段。 */
export function splitConclusion(text: string): string[] {
  if (!text) return []
  return text
    .split(/(?<=[。；;])\s*|\n+/)
    .map((s) => s.trim())
    .filter(Boolean)
}