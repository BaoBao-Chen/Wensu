import { useRef, useState, type ReactNode } from 'react'
import { useHealth, uploadDocuments } from '@/api/queries'
import type { JobHandle } from '@/api/types'
import { ACCEPT_ATTR, DEFAULT_MAX_UPLOAD_MB, validateUploadFiles } from '@/lib/uploadValidation'
import { toast } from '@/store/toastStore'

/**
 * 上传按钮（H-01 / 首页与文档库共用的唯一实现）
 *
 * - 默认行为：选文件 → 校验 → POST /documents/upload-async → onUploaded(handles)
 * - 传了 ``onFiles`` 时只做"选 + 校验"并把合法文件交回调用方（文档库自带任务卡流程）
 * - 被拒文件不静默失败：落到 ``onRejected``（可选）并弹提示
 */
interface UploadButtonProps {
  label?: ReactNode
  className?: string
  title?: string
  multiple?: boolean
  disabled?: boolean
  onFiles?: (files: File[]) => void | Promise<void>
  onUploaded?: (jobs: JobHandle[]) => void | Promise<void>
  onRejected?: (items: { name: string; reason: string }[]) => void
}

export function UploadButton({
  label = '上传文档',
  className = '',
  title,
  multiple = true,
  disabled,
  onFiles,
  onUploaded,
  onRejected,
}: UploadButtonProps) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [busy, setBusy] = useState(false)
  const health = useHealth()
  const maxMb = health.data?.max_upload_size_mb ?? DEFAULT_MAX_UPLOAD_MB

  const pick = () => {
    if (disabled || busy) return
    inputRef.current?.click()
  }

  const handleChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? [])
    e.target.value = '' // 允许重复选同一个文件
    if (files.length === 0) return

    const { ok, rejected } = validateUploadFiles(files, maxMb)
    if (rejected.length > 0) {
      onRejected?.(rejected)
      toast(rejected[0].reason + (rejected.length > 1 ? ` 等 ${rejected.length} 个文件` : ''), 'error')
    }
    if (ok.length === 0) return

    if (onFiles) {
      await onFiles(ok)
      return
    }

    setBusy(true)
    try {
      const jobs = await uploadDocuments(ok)
      toast(`已受理 ${jobs.length} 个文件，正在解析`)
      await onUploaded?.(jobs)
    } catch (err) {
      toast(err instanceof Error ? err.message : '上传失败', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button
        type="button"
        className={className}
        onClick={pick}
        title={title ?? `支持 ${ACCEPT_ATTR}，单文件 ≤ ${maxMb} MB`}
        disabled={disabled || busy}
      >
        {busy ? '上传中…' : label}
      </button>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT_ATTR}
        multiple={multiple}
        hidden
        onChange={handleChange}
      />
    </>
  )
}