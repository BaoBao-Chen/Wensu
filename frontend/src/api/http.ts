/** 统一 fetch 封装：错误体按契约解析为 {detail} */

export const API_BASE: string = (import.meta.env.VITE_API_BASE as string) ?? '/api'

/** mock / real 切换；mock 仅用于本地无后端预览，不发演示数据，正式构建强制 real */
export const API_MODE: 'mock' | 'real' =
  ((import.meta.env.VITE_API_MODE as string) ?? 'mock') === 'real' ? 'real' : 'mock'

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE' | 'PUT'
  body?: unknown
  query?: Record<string, string | number | boolean | undefined>
  headers?: Record<string, string>
  timeoutMs?: number
}

function formatDetail(detail: unknown, fallback: string): string {
  if (detail === undefined || detail === null) return fallback
  if (typeof detail === 'string') return detail || fallback
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((it) => (it && typeof it === 'object' && 'msg' in it ? String((it as { msg: unknown }).msg) : String(it)))
      .filter(Boolean)
    return msgs.length ? msgs.join('；') : fallback
  }
  if (typeof detail === 'object') {
    const obj = detail as Record<string, unknown>
    if (typeof obj.message === 'string' && obj.message) return obj.message
  }
  return String(detail)
}

function buildQuery(query?: RequestOptions['query']): string {
  if (!query) return ''
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === '') continue
    params.set(key, typeof value === 'boolean' ? (value ? 'true' : 'false') : String(value))
  }
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, query, headers, timeoutMs } = options
  const controller = timeoutMs ? new AbortController() : undefined
  const timer = controller && timeoutMs
    ? setTimeout(() => controller.abort(), timeoutMs)
    : undefined
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}${buildQuery(query)}`, {
      method,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        ...headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller?.signal,
    })
  } catch (err) {
    if (controller?.signal.aborted) {
      throw new ApiError(
        `请求超时（等待超过 ${Math.round((timeoutMs ?? 0) / 1000)} 秒），服务或外部模型当前无响应，请稍后重试`,
        0,
      )
    }
    throw new ApiError(err instanceof Error ? err.message : '网络请求失败', 0)
  } finally {
    if (timer !== undefined) clearTimeout(timer)
  }

  if (!res.ok) {
    let detail = `请求失败（${res.status}）`
    try {
      const json = (await res.json()) as { detail?: unknown }
      detail = formatDetail(json.detail, detail)
    } catch {
      // 非 JSON 错误体，保留默认文案
    }
    throw new ApiError(detail, res.status)
  }

  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

/** 从 Content-Disposition 解析文件名（优先 RFC 5987 filename*，回退 filename） */
function fileNameFromDisposition(res: Response, fallback: string): string {
  const header = res.headers.get('content-disposition') ?? ''
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header)
  if (star?.[1]) return decodeURIComponent(star[1])
  const plain = /filename="?([^";]+)"?/i.exec(header)
  if (plain?.[1]) return plain[1]
  return fallback
}

/** multipart 上传：不手动设置 Content-Type，由浏览器按 FormData 自动带 boundary */
export async function requestFormData<T>(
  path: string,
  form: FormData,
): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      body: form,
    })
  } catch (err) {
    throw new ApiError(err instanceof Error ? err.message : '网络请求失败', 0)
  }
  if (!res.ok) {
    let detail = `上传失败（${res.status}）`
    try {
      const json = (await res.json()) as { detail?: string | object }
      if (json.detail !== undefined) {
        detail = typeof json.detail === 'string' ? json.detail : JSON.stringify(json.detail)
      }
    } catch {
      // 非 JSON 错误体，保留默认文案
    }
    throw new ApiError(detail, res.status)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

/** 以二进制流请求接口（导出文件下载用）；失败按 ApiError 抛出 */
export async function requestBlob(
  path: string,
  options: RequestOptions = {},
): Promise<{ blob: Blob; filename: string }> {
  let res: Response
  // 有 body 且调用方没显式给 Content-Type 时补 JSON 头：
  // 否则 FastAPI 会把 JSON 字符串当原始字符串，返回 422 model_attributes_type
  const headers: Record<string, string> = { ...(options.headers ?? {}) }
  if (options.body !== undefined && !Object.keys(headers).some((k) => k.toLowerCase() === 'content-type')) {
    headers['Content-Type'] = 'application/json; charset=utf-8'
  }
  try {
    res = await fetch(`${API_BASE}${path}${buildQuery(options.query)}`, {
      method: options.method ?? 'POST',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    })
  } catch (err) {
    throw new ApiError(err instanceof Error ? err.message : '网络请求失败', 0)
  }
  if (!res.ok) {
    let detail = `导出失败（${res.status}）`
    try {
      const json = (await res.json()) as { detail?: string | object }
      if (json.detail !== undefined) {
        detail = typeof json.detail === 'string' ? json.detail : JSON.stringify(json.detail)
      }
    } catch {
      // 非 JSON 错误体
    }
    throw new ApiError(detail, res.status)
  }
  const blob = await res.blob()
  return { blob, filename: fileNameFromDisposition(res, 'export.bin') }
}

/** 将已校验成功的 Blob 触发浏览器下载（用户手势内每次单独触发一个文件） */
export function saveBlobToFile(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  a.style.display = 'none'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  window.setTimeout(() => URL.revokeObjectURL(url), 10000)
}
