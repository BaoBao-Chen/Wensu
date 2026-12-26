import { useToastStore } from '@/store/toastStore'

/** 全局轻提示容器：挂在 AppShell 顶层，右下角堆叠，自动消失可点掉 */
export function ToastHost() {
  const items = useToastStore((s) => s.items)
  const dismiss = useToastStore((s) => s.dismiss)

  if (items.length === 0) return null

  return (
    <div className="toast-host" role="status" aria-live="polite">
      {items.map((t) => (
        <button
          key={t.id}
          type="button"
          className={`toast toast-${t.kind}`}
          onClick={() => dismiss(t.id)}
          title="点击关闭"
        >
          {t.text}
        </button>
      ))}
    </div>
  )
}