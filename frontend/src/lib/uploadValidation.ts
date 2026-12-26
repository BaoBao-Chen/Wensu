/**
 * 上传前置校验（L-15）：白名单与后端 ``ALLOWED_SUFFIXES`` 同源，
 * 体积上限从 ``GET /api/health`` 的 ``max_upload_size_mb`` 取，不在前端写死。
 */

/** 与 backend/app/api/routes_documents.py 的 ALLOWED_SUFFIXES 保持一致 */
export const ALLOWED_EXT = ['.pdf', '.docx', '.md', '.markdown', '.txt', '.html', '.htm']

/** 后端缺省阈值（config.upload_max_size_mb），health 拿不到时兜底 */
export const DEFAULT_MAX_UPLOAD_MB = 50

export interface RejectedFile {
  name: string
  reason: string
}

export interface ValidationResult {
  ok: File[]
  rejected: RejectedFile[]
}

function extOf(name: string): string {
  const idx = name.lastIndexOf('.')
  return idx < 0 ? '' : name.slice(idx).toLowerCase()
}

export function validateUploadFiles(
  files: File[],
  maxMb: number = DEFAULT_MAX_UPLOAD_MB,
): ValidationResult {
  const ok: File[] = []
  const rejected: RejectedFile[] = []
  const limit = maxMb * 1024 * 1024

  for (const file of files) {
    const ext = extOf(file.name)
    if (!ALLOWED_EXT.includes(ext)) {
      rejected.push({
        name: file.name,
        reason: ext ? `不支持的格式 ${ext}` : '无法识别的文件类型',
      })
      continue
    }
    if (file.size > limit) {
      rejected.push({
        name: file.name,
        reason: `超过 ${maxMb} MB（当前 ${(file.size / 1024 / 1024).toFixed(1)} MB）`,
      })
      continue
    }
    if (file.size === 0) {
      rejected.push({ name: file.name, reason: '空文件' })
      continue
    }
    ok.push(file)
  }
  return { ok, rejected }
}

/** accept 属性：与白名单同源，避免两边漂移 */
export const ACCEPT_ATTR = ALLOWED_EXT.join(',')